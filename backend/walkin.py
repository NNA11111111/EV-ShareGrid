"""Walk-in và hàng chờ ảo theo trạm (ticket 19, EV-T13).

Walk-in là một ``charging_request`` bình thường (``arrival_time`` = lúc gửi) đi qua đúng đường
đặt lịch (kiểm bốn điều kiện, idempotency, hàng đợi job). Module này chỉ thêm trạng thái hàng
chờ trên chính request (migration 190):

- ``WAITING``: chưa có cổng rảnh. Thứ tự FIFO theo ``walkin_queued_at``; ETA là **ước tính**
  từ lịch đã commit (``eta_source = "ESTIMATE"``).
- ``HELD``: tới lượt. Một cổng rảnh được giữ tới ``hold_expires_at`` (``WALKIN_HOLD_MINUTES``,
  15–20'); snapshot gửi cổng đó làm ``locked_port_id`` nên solver xếp xe vào đúng cổng.
- ``SEATED`` khi check-in; ``EXPIRED`` khi hết giờ giữ (sweeper đánh NO_SHOW, gọi người kế).

"Cổng rảnh" cho walk-in: ACTIVE, đúng đầu nối, không có phiên đang mở, không bị walk-in khác
giữ, và **không có lịch đã xếp** (của request còn hoạt động, trừ walk-in đang chờ) từ slot hiện
tại tới giờ rời của walk-in: walk-in không chen lịch của người đã đặt trước.

Mọi hàm chạy trong transaction của người gọi (route, sweeper).
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from backend.jobs import enqueue_optimization
from backend.clock import SLOT, SLOT_HOURS, VN_TZ, vn_iso


DEFAULT_HOLD_MINUTES = 15
MIN_HOLD_MINUTES, MAX_HOLD_MINUTES = 15, 20
ACTIVE_STATUSES = ("PENDING", "SCHEDULED", "CONFIRMED", "CHARGING")
WAITABLE_STATUSES = ("PENDING", "SCHEDULED", "CONFIRMED")


def hold_window(minutes: int | None = None) -> timedelta:
    """Thời gian giữ cổng khi tới lượt: env ``WALKIN_HOLD_MINUTES``, kẹp trong 15–20 phút."""
    if minutes is None:
        minutes = int(os.getenv("WALKIN_HOLD_MINUTES", str(DEFAULT_HOLD_MINUTES)))
    return timedelta(minutes=min(MAX_HOLD_MINUTES, max(MIN_HOLD_MINUTES, int(minutes))))


def _dicts(cursor: Any) -> list[dict[str, Any]]:
    rows = cursor.fetchall()
    if not rows:
        return []
    if isinstance(rows[0], Mapping):
        return [dict(row) for row in rows]
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in rows]


def _one(cursor: Any, query: str, params: Any = ()) -> dict[str, Any] | None:
    cursor.execute(query, params)
    rows = _dicts(cursor)
    return rows[0] if rows else None


def _all(cursor: Any, query: str, params: Any = ()) -> list[dict[str, Any]]:
    cursor.execute(query, params)
    return _dicts(cursor)


def _lock_station(cursor: Any, station_id: int) -> None:
    """Một hàng chờ mỗi trạm: giải phóng cổng đồng thời không cấp một cổng cho hai người."""
    cursor.execute(
        "SELECT pg_advisory_xact_lock(hashtext('walkin.station'), %s)", (int(station_id),),
    )


_BOOKED_ON_PORT = f"""
    SELECT 1 FROM schedule sc
    JOIN charging_request o ON o.request_id = sc.request_id
    WHERE sc.port_id = p.port_id AND sc.is_active
      AND sc.slot_start + INTERVAL '15 minutes' > %(at)s AND sc.slot_start < %(departure)s
      AND o.status IN {ACTIVE_STATUSES!r}
      AND o.walkin_status IS DISTINCT FROM 'WAITING'
"""

_HELD_BY_OTHER = f"""
    SELECT 1 FROM charging_request h
    WHERE h.held_port_id = p.port_id AND h.walkin_status = 'HELD'
      AND h.hold_expires_at > %(at)s AND h.status IN {ACTIVE_STATUSES!r}
"""

_SESSION_ON_PORT = """
    SELECT 1 FROM charging_session cs
    WHERE cs.port_id = p.port_id AND cs.status = 'IN_PROGRESS' AND cs.end_time IS NULL
"""


def free_port(cursor: Any, station_id: int, connector_type: str, at: datetime,
              departure: datetime) -> dict[str, Any] | None:
    """Cổng rảnh từ ``at`` tới ``departure`` cho walk-in (xem docstring module), hoặc None."""
    return _one(
        cursor,
        f"""
        SELECT p.port_id, p.port_code FROM port p
        WHERE p.station_id = %(station_id)s AND p.connector_type = %(connector)s AND p.status = 'ACTIVE'
          AND NOT EXISTS ({_BOOKED_ON_PORT})
          AND NOT EXISTS ({_HELD_BY_OTHER})
          AND NOT EXISTS ({_SESSION_ON_PORT})
        ORDER BY p.max_power_kw DESC, p.port_code, p.port_id
        LIMIT 1
        """,
        {"station_id": station_id, "connector": connector_type, "at": at, "departure": departure},
    )


_WALKIN_ROW = """
    SELECT cr.request_id, cr.user_id, cr.cluster_id, cr.station_id, cr.status, cr.departure_time,
           cr.energy_needed_kwh, cr.max_kw_snapshot, cr.walkin_status, cr.walkin_queued_at,
           cr.held_port_id, cr.hold_expires_at, vm.connector_type, s.name AS station_name
    FROM charging_request cr
    JOIN vehicle v ON v.vehicle_id = cr.vehicle_id
    JOIN vehicle_model vm ON vm.model_id = v.model_id
    JOIN charging_station s ON s.station_id = cr.station_id
"""


def enter(cursor: Any, request_id: int, *, at: datetime) -> dict[str, Any]:
    """Đưa request vừa tạo vào hàng chờ của trạm; tới lượt ngay nếu có cổng rảnh."""
    cursor.execute(
        """
        UPDATE charging_request
        SET is_walk_in = TRUE, walkin_status = 'WAITING', walkin_queued_at = %s
        WHERE request_id = %s
        RETURNING station_id
        """,
        (at, request_id),
    )
    station_id = int(_dicts(cursor)[0]["station_id"])
    promote(cursor, station_id, at=at)
    return state(cursor, request_id, at=at)


def promote(cursor: Any, station_id: int, *, at: datetime) -> list[int]:
    """Cấp cổng rảnh cho người chờ theo thứ tự FIFO; trả request_id vừa được giữ cổng.

    Mỗi người được giữ cổng nhận thông báo ``WALKIN_PORT_HELD`` và cụm vào hàng đợi tối ưu
    (trigger ``WALKIN_HELD``) để solver xếp xe vào cổng đã giữ.
    """
    _lock_station(cursor, station_id)
    waiting = _all(
        cursor,
        _WALKIN_ROW + f"""
        WHERE cr.station_id = %s AND cr.walkin_status = 'WAITING'
          AND cr.status IN {WAITABLE_STATUSES!r} AND cr.departure_time > %s
        ORDER BY cr.walkin_queued_at, cr.request_id
        FOR UPDATE OF cr SKIP LOCKED
        """,
        (station_id, at),
    )
    held: list[int] = []
    expires = at + hold_window()
    for walker in waiting:
        port = free_port(cursor, station_id, walker["connector_type"], at, walker["departure_time"])
        if port is None:
            continue
        request_id = int(walker["request_id"])
        cursor.execute(
            """
            UPDATE charging_request
            SET walkin_status = 'HELD', held_port_id = %s, hold_expires_at = %s
            WHERE request_id = %s
            """,
            (port["port_id"], expires, request_id),
        )
        cursor.execute(
            """
            INSERT INTO notification (user_id, request_id, type, title, body, payload_json)
            VALUES (%s, %s, 'WALKIN_PORT_HELD', %s, %s, %s::jsonb)
            """,
            (
                walker["user_id"], request_id, "Đã tới lượt sạc của bạn",
                f"Yêu cầu sạc #{request_id}: cổng {port['port_code']} tại {walker['station_name']} "
                f"được giữ cho bạn tới {expires.astimezone(VN_TZ):%H:%M}. "
                "Hãy check-in trước giờ này, quá giờ cổng sẽ được nhường cho người kế tiếp.",
                json.dumps({
                    "request_id": request_id, "station_id": station_id,
                    "port_id": int(port["port_id"]), "port_code": port["port_code"],
                    "hold_expires_at": vn_iso(expires),
                }),
            ),
        )
        enqueue_optimization(cursor, int(walker["cluster_id"]), "WALKIN_HELD", request_ids=[request_id])
        held.append(request_id)
    return held


def promote_all(cursor: Any, *, at: datetime) -> list[int]:
    """Sweeper: thử cấp cổng ở mọi trạm còn người chờ (bắt cả cổng rảnh do đổi lịch, cổng sửa xong)."""
    stations = _all(
        cursor,
        f"""
        SELECT DISTINCT station_id FROM charging_request
        WHERE walkin_status = 'WAITING' AND status IN {WAITABLE_STATUSES!r} AND departure_time > %s
        ORDER BY station_id
        """,
        (at,),
    )
    held: list[int] = []
    for row in stations:
        held.extend(promote(cursor, int(row["station_id"]), at=at))
    return held


def _charge_duration(walker: Mapping[str, Any], port_kw: Decimal) -> timedelta:
    """Thời gian sạc ước tính của một walk-in đứng trước: kWh cần / công suất, làm tròn lên slot."""
    power = min(Decimal(walker["max_kw_snapshot"]), port_kw)
    if power <= 0:
        return SLOT
    slots = math.ceil(Decimal(walker["energy_needed_kwh"]) / (power * SLOT_HOURS))
    return SLOT * max(1, slots)


def _estimate_eta(cursor: Any, walker: Mapping[str, Any], ahead: list[dict[str, Any]],
                  at: datetime) -> datetime | None:
    """ETA tới lượt: giờ một cổng phù hợp hết lịch đã xếp (trước giờ rời), sau khi những người
    đứng trước cùng đầu nối lần lượt dùng cổng sớm nhất trong thời gian sạc ước tính của họ.

    None khi không cổng nào rảnh kịp trước giờ rời.
    """
    departure = walker["departure_time"]
    ports = _all(
        cursor,
        f"""
        SELECT p.port_id, p.max_power_kw,
               GREATEST(
                   %(at)s,
                   (SELECT MAX(sc.slot_start) + INTERVAL '15 minutes' FROM schedule sc
                    JOIN charging_request o ON o.request_id = sc.request_id
                    WHERE sc.port_id = p.port_id AND sc.is_active
                      AND sc.slot_start + INTERVAL '15 minutes' > %(at)s AND sc.slot_start < %(departure)s
                      AND o.status IN {ACTIVE_STATUSES!r}
                      AND o.walkin_status IS DISTINCT FROM 'WAITING'),
                   (SELECT MAX(h.hold_expires_at) FROM charging_request h
                    WHERE h.held_port_id = p.port_id AND h.walkin_status = 'HELD'
                      AND h.hold_expires_at > %(at)s AND h.status IN {ACTIVE_STATUSES!r}
                      AND h.request_id <> %(request_id)s)
               ) AS free_at
        FROM port p
        WHERE p.station_id = %(station_id)s AND p.connector_type = %(connector)s AND p.status = 'ACTIVE'
        """,
        {"at": at, "departure": departure, "station_id": walker["station_id"],
         "connector": walker["connector_type"], "request_id": walker["request_id"]},
    )
    free_at = {int(port["port_id"]): port["free_at"] for port in ports}
    port_kw = {int(port["port_id"]): Decimal(port["max_power_kw"]) for port in ports}
    for other in ahead:
        if other["connector_type"] != walker["connector_type"]:
            continue
        usable = [pid for pid, when in free_at.items() if when < other["departure_time"]]
        if not usable:
            continue
        pid = min(usable, key=lambda item: (free_at[item], item))
        finish = free_at[pid] + _charge_duration(other, port_kw[pid])
        free_at[pid] = min(finish, other["departure_time"])
    candidates = [when for when in free_at.values() if when < departure]
    return min(candidates) if candidates else None


def state(cursor: Any, request_id: int, *, at: datetime) -> dict[str, Any] | None:
    """Trạng thái hàng chờ của một request (None nếu không phải walk-in)."""
    walker = _one(cursor, _WALKIN_ROW + " WHERE cr.request_id = %s AND cr.is_walk_in", (request_id,))
    if walker is None:
        return None
    body: dict[str, Any] = {
        "state": walker["walkin_status"],
        "request_status": walker["status"],
        "station_id": int(walker["station_id"]),
        "queued_at": vn_iso(walker["walkin_queued_at"]),
        "position": None,
        "queue_length": 0,
        "eta": None,
        "eta_source": None,
        "held_port_id": None,
        "port_code": None,
        "hold_expires_at": None,
        "hold_minutes": int(hold_window().total_seconds() // 60),
    }
    queue = _all(
        cursor,
        _WALKIN_ROW + f"""
        WHERE cr.station_id = %s AND cr.walkin_status = 'WAITING'
          AND cr.status IN {WAITABLE_STATUSES!r} AND cr.departure_time > %s
        ORDER BY cr.walkin_queued_at, cr.request_id
        """,
        (walker["station_id"], at),
    )
    body["queue_length"] = len(queue)
    if walker["walkin_status"] == "WAITING" and walker["status"] in WAITABLE_STATUSES:
        ids = [int(row["request_id"]) for row in queue]
        if request_id in ids:
            index = ids.index(request_id)
            body["position"] = index + 1
            body["eta"] = vn_iso(_estimate_eta(cursor, walker, queue[:index], at))
            body["eta_source"] = "ESTIMATE"
    elif walker["walkin_status"] == "HELD":
        port = _one(cursor, "SELECT port_code FROM port WHERE port_id = %s", (walker["held_port_id"],))
        body["held_port_id"] = int(walker["held_port_id"])
        body["port_code"] = port["port_code"] if port else None
        body["hold_expires_at"] = vn_iso(walker["hold_expires_at"])
    return body
