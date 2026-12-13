"""Máy trạng thái request và vòng đời phiên sạc (ticket 11, EV-T08; ARCHITECTURE_REVIEW §5).

Một chỗ sở hữu bảng chuyển trạng thái hợp lệ và mọi tác dụng phụ của nó: đóng
``charging_session`` (``end_time``, ``energy_kwh``, ``soc_end``, ``stop_reason``), ngừng slot
tương lai, ghi thông báo, xếp cụm vào hàng đợi tối ưu lại. Route và worker chỉ gọi
``transition(cursor, request_id, event, ...)`` trong transaction của mình.

Không có telemetry: năng lượng đã nạp là **ước tính theo lịch đã commit** (slot active của
request, công suất × thời gian chồng lên phiên) và luôn gắn ``is_simulated = TRUE``.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
import json
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from backend import tariff_book, walkin
from backend.db import dict_cursor, transaction
from backend.jobs import enqueue_optimization
from backend.clock import SLOT, VN_TZ


logger = logging.getLogger(__name__)

KWH = Decimal("0.000001")
# Thời gian chờ check-in sau giờ đến trước khi đánh dấu NO_SHOW (env NO_SHOW_GRACE_MINUTES).
DEFAULT_GRACE_MINUTES = 15


_CHARGING = frozenset({"CHARGING"})
_BOOKED = frozenset({"SCHEDULED", "CONFIRMED"})

# Sự kiện → (trạng thái được phép đi từ, trạng thái đích). confirm/cancel/check-in vẫn do
# route của chúng kiểm (request_actions.py); các sự kiện dưới đây đi qua ``transition``.
TRANSITIONS: dict[str, tuple[frozenset[str], str | None]] = {
    # USER
    "STOP": (_CHARGING, "DONE"),
    "COMPLETE": (_CHARGING, "DONE"),
    "REPORT_LATE": (frozenset({"PENDING", "SCHEDULED", "CONFIRMED"}), None),  # giữ trạng thái
    # Sweeper (worker)
    "DEPARTURE_REACHED": (_CHARGING, "DONE"),
    "ENERGY_DELIVERED": (_CHARGING, "DONE"),
    "NO_SHOW": (_BOOKED, "NO_SHOW"),
    # Walk-in được giữ cổng nhưng không check-in trước hold_expires_at (ticket 19)
    "HOLD_EXPIRED": (frozenset({"PENDING", "SCHEDULED", "CONFIRMED"}), "NO_SHOW"),
    "EXPIRE": (frozenset({"PENDING"}), "FAILED"),
    # ADMIN hủy duyệt trạm khi xe đang sạc
    "STATION_UNAVAILABLE": (_CHARGING, "DONE"),
}

# Sự kiện đóng phiên → stop_reason ghi vào charging_session.
STOP_REASONS = {
    "STOP": "USER_STOPPED",
    "COMPLETE": "COMPLETED",
    "DEPARTURE_REACHED": "DEPARTURE_REACHED",
    "ENERGY_DELIVERED": "ENERGY_DELIVERED",
    "STATION_UNAVAILABLE": "STATION_UNAVAILABLE",
}

# trigger_type của job tối ưu lại khi sự kiện của USER giải phóng slot tương lai
# (sweeper gộp một job ``SWEEP`` mỗi cụm; ADMIN route tự xếp job của mình).
TRIGGERS = {
    "STOP": "SESSION_STOPPED",
    "COMPLETE": "SESSION_COMPLETED",
    "REPORT_LATE": "LATE_ARRIVAL",
}

ACTION_LABELS = {
    "STOP": "dừng sạc",
    "COMPLETE": "hoàn tất phiên sạc",
    "REPORT_LATE": "báo đến trễ",
}

_DONE_TEXT = {
    "STOP": "bạn đã dừng sạc",
    "COMPLETE": "bạn đã hoàn tất phiên",
    "DEPARTURE_REACHED": "đã tới giờ rời",
    "ENERGY_DELIVERED": "đã nạp đủ điện theo yêu cầu",
    "STATION_UNAVAILABLE": "trạm vừa bị quản trị viên tạm ngừng",
}


class LifecycleError(Exception):
    """Lỗi nghiệp vụ có mã; route đổi thành ``{"detail": {code, message, details, suggestions}}``."""

    status_code = 409

    def __init__(self, code: str, message: str, details: Mapping[str, Any] | None = None,
                 suggestions: list[Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})
        self.suggestions = list(suggestions or [])

    def to_detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details,
                "suggestions": self.suggestions}


class RequestNotFound(LifecycleError):
    status_code = 404

    def __init__(self, request_id: int) -> None:
        super().__init__("REQUEST_NOT_FOUND", "Không tìm thấy yêu cầu sạc.", {"request_id": request_id})


class InvalidTransition(LifecycleError):
    status_code = 409


class InvalidLateArrival(LifecycleError):
    status_code = 422


@dataclass
class TransitionResult:
    request_id: int
    user_id: int
    cluster_id: int
    event: str
    from_status: str
    status: str
    at: datetime
    session: dict[str, Any] | None = None
    freed_slots: int = 0
    job_id: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _row(cursor: Any, row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    if isinstance(row, Mapping):
        return dict(row)
    return {column[0]: value for column, value in zip(cursor.description, row)}


def _one(cursor: Any, query: str, params: Any = ()) -> dict[str, Any] | None:
    cursor.execute(query, params)
    return _row(cursor, cursor.fetchone())


def _all(cursor: Any, query: str, params: Any = ()) -> list[dict[str, Any]]:
    cursor.execute(query, params)
    return [_row(cursor, row) for row in cursor.fetchall()]


def db_now(cursor: Any) -> datetime:
    return _one(cursor, "SELECT CURRENT_TIMESTAMP AS now")["now"]


def floor_slot(instant: datetime) -> datetime:
    local = instant.astimezone(VN_TZ)
    return local.replace(minute=local.minute - local.minute % 15, second=0, microsecond=0)


def iso(instant: datetime | None) -> str | None:
    return None if instant is None else instant.astimezone(VN_TZ).isoformat()


def _overlap_hours(slot_start: datetime, lower: datetime, upper: datetime) -> Decimal:
    start = max(slot_start, lower)
    end = min(slot_start + SLOT, upper)
    if end <= start:
        return Decimal(0)
    return Decimal(str((end - start).total_seconds())) / Decimal(3600)


def scheduled_delivery(
    cursor: Any, request: Mapping[str, Any], since: datetime, until: datetime,
) -> tuple[Decimal, Decimal]:
    """(kWh, tiền điện VND) theo lịch active của request trong ``[floor_slot(since), until)``.

    Phiên bắt đầu giữa slot vẫn tính cả slot đó (lịch đã cấp nguyên slot cho xe). Đơn giá:
    ``schedule.unit_price_vnd`` đã chốt, dòng cũ NULL → biểu giá của cụm tại slot.
    """
    lower = floor_slot(since)
    if until <= lower:
        return Decimal(0), Decimal(0)
    rows = _all(
        cursor,
        """
        SELECT slot_start, power_kw, unit_price_vnd FROM schedule
        WHERE request_id = %s AND is_active AND slot_start < %s
          AND slot_start + INTERVAL '15 minutes' > %s
        ORDER BY slot_start
        """,
        (request["request_id"], until, lower),
    )
    timeline = None
    energy = cost = Decimal(0)
    for row in rows:
        kwh = Decimal(row["power_kw"]) * _overlap_hours(row["slot_start"], lower, until)
        price = row["unit_price_vnd"]
        if price is None:
            if timeline is None:
                timeline = tariff_book.timeline(cursor, request["cluster_id"], lower, until + SLOT)
            price = tariff_book.find(timeline, row["slot_start"]).price_vnd_kwh
        energy += kwh
        cost += kwh * Decimal(price)
    return energy, cost


def _soc_after(request: Mapping[str, Any], soc_start: Any, energy: Decimal) -> Decimal:
    battery = Decimal(request["battery_kwh_snapshot"])
    efficiency = Decimal(request["eta"] or "0.90")
    start = Decimal(soc_start if soc_start is not None else request["soc_now"])
    soc = start + energy * efficiency / battery * 100
    return min(soc, Decimal(request["soc_target"]), Decimal(100)).quantize(Decimal("0.01"))


def _session_energy(cursor: Any, request: Mapping[str, Any], session: Mapping[str, Any],
                    until: datetime) -> tuple[Decimal, Decimal]:
    """Năng lượng ước tính của phiên tới ``until``, không vượt phần còn cần của request."""
    energy, cost = scheduled_delivery(cursor, request, session["start_time"], until)
    earlier = _one(
        cursor,
        "SELECT COALESCE(SUM(energy_kwh), 0) AS kwh FROM charging_session "
        "WHERE request_id = %s AND session_id <> %s",
        (request["request_id"], session["session_id"]),
    )["kwh"]
    room = max(Decimal(0), Decimal(request["energy_needed_kwh"]) - Decimal(earlier))
    if energy > room:
        cost = cost * room / energy if energy else Decimal(0)
        energy = room
    energy = max(energy, Decimal(session["energy_kwh"] or 0))
    return energy.quantize(KWH), cost.quantize(Decimal("0.01"))


def _lock_request(cursor: Any, request_id: int, user_id: int | None) -> dict[str, Any]:
    query = """
        SELECT request_id, user_id, cluster_id, station_id, status, arrival_time, departure_time,
               soc_now, soc_target, battery_kwh_snapshot, eta, energy_needed_kwh, walkin_status
        FROM charging_request WHERE request_id = %s
    """
    params: tuple[Any, ...] = (request_id,)
    if user_id is not None:
        query += " AND user_id = %s"
        params += (user_id,)
    request = _one(cursor, query + " FOR UPDATE", params)
    if request is None:
        raise RequestNotFound(request_id)
    return request


def _check_allowed(request: Mapping[str, Any], event: str) -> None:
    allowed, _target = TRANSITIONS[event]
    status = str(request["status"])
    if status not in allowed:
        raise InvalidTransition(
            "INVALID_TRANSITION",
            f"Không thể {ACTION_LABELS.get(event, event.lower())} khi yêu cầu đang ở trạng thái {status}.",
            {"request_id": int(request["request_id"]), "status": status, "action": event,
             "allowed_from": sorted(allowed)},
        )


def _close_session(cursor: Any, request: Mapping[str, Any], event: str, at: datetime) -> dict[str, Any] | None:
    session = _one(
        cursor,
        """
        SELECT session_id, port_id, start_time, soc_start, energy_kwh FROM charging_session
        WHERE request_id = %s AND status = 'IN_PROGRESS' AND end_time IS NULL
        ORDER BY start_time DESC LIMIT 1 FOR UPDATE
        """,
        (request["request_id"],),
    )
    if session is None:
        return None
    end = max(at, session["start_time"])
    energy, cost = _session_energy(cursor, request, session, end)
    soc_end = _soc_after(request, session["soc_start"], energy)
    stop_reason = STOP_REASONS[event]
    cursor.execute(
        """
        UPDATE charging_session
        SET end_time = %s, energy_kwh = %s, soc_end = %s, cost_energy_vnd = %s,
            total_vnd = %s + COALESCE(cost_service_vnd, 0), stop_reason = %s,
            status = 'COMPLETED', is_simulated = TRUE
        WHERE session_id = %s
        """,
        (end, energy, soc_end, cost, cost, stop_reason, session["session_id"]),
    )
    return {
        "session_id": int(session["session_id"]),
        "port_id": int(session["port_id"]) if session["port_id"] is not None else None,
        "start_time": session["start_time"],
        "end_time": end,
        "energy_kwh": energy,
        "soc_end": soc_end,
        "cost_energy_vnd": cost,
        "stop_reason": stop_reason,
        "is_simulated": True,
    }


def _retire_slots(cursor: Any, request_id: int, condition: str, params: tuple[Any, ...]) -> int:
    cursor.execute(
        f"UPDATE schedule SET is_active = FALSE WHERE request_id = %s AND is_active AND {condition}",
        (request_id, *params),
    )
    return int(cursor.rowcount or 0)


def _notify(cursor: Any, request: Mapping[str, Any], kind: str, title: str, body: str) -> None:
    cursor.execute(
        "INSERT INTO notification (user_id, request_id, type, title, body) VALUES (%s, %s, %s, %s, %s)",
        (request["user_id"], request["request_id"], kind, title, body),
    )


def _kwh_text(value: Decimal) -> str:
    return f"{value:.2f}".replace(".", ",")


def _hhmm(instant: datetime) -> str:
    return instant.astimezone(VN_TZ).strftime("%H:%M")


def _set_status(cursor: Any, request_id: int, status: str) -> None:
    cursor.execute("UPDATE charging_request SET status = %s WHERE request_id = %s", (status, request_id))


def _finish(cursor: Any, request: Mapping[str, Any], result: TransitionResult) -> None:
    """CHARGING → DONE: đóng phiên với năng lượng ước tính, nhả slot tương lai, thông báo."""
    at = result.at
    if result.event == "DEPARTURE_REACHED":
        at = min(at, request["departure_time"])
    session = _close_session(cursor, request, result.event, at)
    result.session = session
    # Slot đã bắt đầu giữ lại làm lịch sử (năng lượng đã tính từ nó); slot tương lai được nhả.
    result.freed_slots = _retire_slots(cursor, result.request_id, "slot_start >= %s", (result.at,))
    delivered = session["energy_kwh"] if session else Decimal(0)
    shortfall = max(Decimal(0), Decimal(request["energy_needed_kwh"]) - delivered)
    cursor.execute(
        "UPDATE charging_request SET status = 'DONE', shortfall_kwh = %s WHERE request_id = %s",
        (shortfall, result.request_id),
    )
    kind = "STATION_UNAVAILABLE" if result.event == "STATION_UNAVAILABLE" else "SESSION_DONE"
    _notify(
        cursor, request, kind, "Phiên sạc đã kết thúc",
        f"Yêu cầu sạc #{result.request_id} kết thúc lúc {_hhmm(at)} vì "
        f"{_DONE_TEXT[result.event]}. Đã nạp ước tính {_kwh_text(delivered)} kWh theo lịch [Mô phỏng]"
        + (f", còn thiếu {_kwh_text(shortfall)} kWh." if shortfall > Decimal("0.005") else "."),
    )


def _report_late(cursor: Any, request: Mapping[str, Any], result: TransitionResult,
                 new_arrival: datetime | None) -> None:
    """Báo ETA mới trước khi đến: dời ``arrival_time``, nhả slot bắt đầu trước giờ đến mới."""
    if new_arrival is None or new_arrival.tzinfo is None:
        raise ValueError("REPORT_LATE needs a timezone-aware new_arrival")
    arrival, departure = request["arrival_time"], request["departure_time"]
    details = {"request_id": result.request_id, "arrival_time": iso(arrival),
               "departure_time": iso(departure), "new_arrival_time": iso(new_arrival)}
    if new_arrival <= arrival or new_arrival <= result.at:
        raise InvalidLateArrival(
            "LATE_ARRIVAL_INVALID",
            f"Giờ đến mới phải sau giờ đến đã đặt ({_hhmm(arrival)}) và sau thời điểm hiện tại.",
            details,
        )
    if new_arrival >= departure:
        raise InvalidLateArrival(
            "LATE_ARRIVAL_INVALID",
            f"Giờ đến mới phải trước giờ rời {_hhmm(departure)}. Nếu không kịp, hãy hủy và đặt lại.",
            details,
        )
    result.freed_slots = _retire_slots(
        cursor, result.request_id,
        "slot_start < %s AND slot_start + INTERVAL '15 minutes' > %s", (new_arrival, result.at),
    )
    cursor.execute(
        "UPDATE charging_request SET arrival_time = %s WHERE request_id = %s",
        (new_arrival, result.request_id),
    )
    result.extra = {"previous_arrival_time": arrival, "arrival_time": new_arrival,
                    "departure_time": departure}


def transition(
    cursor: Any,
    request_id: int,
    event: str,
    *,
    user_id: int | None = None,
    at: datetime | None = None,
    enqueue: bool = True,
    new_arrival: datetime | None = None,
) -> TransitionResult:
    """Áp một sự kiện lên request (khóa ``FOR UPDATE``) trong transaction của người gọi.

    ``user_id``: chỉ chủ request (route USER); None cho worker/ADMIN. Sai trạng thái →
    ``InvalidTransition`` (409 ``INVALID_TRANSITION``). ``enqueue=False``: người gọi tự xếp
    job (sweeper gộp theo cụm). ``new_arrival``: giờ đến mới của ``REPORT_LATE``.
    """
    if event not in TRANSITIONS:
        raise ValueError(f"Unknown lifecycle event {event!r}")
    request = _lock_request(cursor, request_id, user_id)
    _check_allowed(request, event)
    at = at or db_now(cursor)
    target = TRANSITIONS[event][1] or str(request["status"])
    result = TransitionResult(
        request_id=int(request["request_id"]), user_id=int(request["user_id"]),
        cluster_id=int(request["cluster_id"]), event=event, from_status=str(request["status"]),
        status=target, at=at,
    )

    if event == "REPORT_LATE":
        _report_late(cursor, request, result, new_arrival)
    elif target == "DONE":
        _finish(cursor, request, result)
    elif event == "NO_SHOW":
        # Xe không tới: nhả cả slot hiện tại (chưa ai dùng) lẫn slot tương lai.
        result.freed_slots = _retire_slots(
            cursor, result.request_id, "slot_start + INTERVAL '15 minutes' > %s", (at,),
        )
        _set_status(cursor, result.request_id, target)
        _notify(
            cursor, request, "NO_SHOW", "Lịch sạc đã bị giải phóng",
            f"Yêu cầu sạc #{result.request_id}: quá giờ đến {_hhmm(request['arrival_time'])} "
            f"mà chưa check-in nên lịch từ {_hhmm(at)} đã được nhả cho xe khác. "
            "Hãy đặt lại nếu bạn vẫn cần sạc.",
        )
    elif event == "HOLD_EXPIRED":
        result.freed_slots = _retire_slots(
            cursor, result.request_id, "slot_start + INTERVAL '15 minutes' > %s", (at,),
        )
        cursor.execute(
            "UPDATE charging_request SET status = 'NO_SHOW', walkin_status = 'EXPIRED' WHERE request_id = %s",
            (result.request_id,),
        )
        _notify(
            cursor, request, "NO_SHOW", "Đã hết giờ giữ cổng",
            f"Yêu cầu sạc #{result.request_id}: quá giờ giữ cổng lúc {_hhmm(at)} mà chưa check-in "
            "nên cổng đã được nhường cho người kế tiếp trong hàng chờ. "
            "Hãy quét lại mã QR tại trạm nếu bạn vẫn cần sạc.",
        )
    elif event == "EXPIRE":
        result.freed_slots = _retire_slots(
            cursor, result.request_id, "slot_start + INTERVAL '15 minutes' > %s", (at,),
        )
        _set_status(cursor, result.request_id, target)
        _notify(
            cursor, request, "REQUEST_EXPIRED", "Yêu cầu sạc đã hết hạn",
            f"Yêu cầu sạc #{result.request_id} chưa được xếp lịch trước giờ rời "
            f"{_hhmm(request['departure_time'])} nên đã đóng.",
        )

    # Cổng có thể vừa rảnh: người đầu hàng chờ walk-in của trạm được giữ cổng (ticket 19).
    if target in {"DONE", "NO_SHOW", "FAILED"}:
        result.extra["walkin_held"] = walkin.promote(cursor, int(request["station_id"]), at=at)

    # Báo trễ luôn xếp job: cửa sổ sạc đã đổi dù chưa có slot nào bị nhả.
    if enqueue and event in TRIGGERS and (result.freed_slots or event == "REPORT_LATE"):
        result.job_id = enqueue_optimization(
            cursor, result.cluster_id, TRIGGERS[event], request_ids=[result.request_id],
        )
    return result


_ACTIVE_STATUSES = frozenset({"PENDING", "SCHEDULED", "CONFIRMED", "CHARGING"})


def progress(cursor: Any, request_id: int, *, user_id: int, at: datetime | None = None) -> dict[str, Any]:
    """Tiến độ sạc cho USER: kWh đã nạp, SOC ước tính, công suất slot hiện tại, giờ xong dự kiến.

    Phiên đang mở: ước tính theo lịch tới ``at`` (gồm phần đã qua của slot hiện tại). Phiên đã
    đóng: số đã ghi khi đóng. Mọi số là ước tính theo lịch, ``is_simulated = True``.
    """
    request = _one(
        cursor,
        """
        SELECT request_id, user_id, cluster_id, status, arrival_time, departure_time, soc_now,
               soc_target, battery_kwh_snapshot, eta, energy_needed_kwh
        FROM charging_request WHERE request_id = %s AND user_id = %s
        """,
        (request_id, user_id),
    )
    if request is None:
        raise RequestNotFound(request_id)
    at = at or db_now(cursor)
    status = str(request["status"])
    session = _one(
        cursor,
        """
        SELECT cs.session_id, cs.port_id, p.port_code, cs.start_time, cs.end_time, cs.soc_start,
               cs.soc_end, cs.energy_kwh, cs.stop_reason, cs.status
        FROM charging_session cs LEFT JOIN port p ON p.port_id = cs.port_id
        WHERE cs.request_id = %s ORDER BY cs.start_time DESC, cs.session_id DESC LIMIT 1
        """,
        (request_id,),
    )
    closed = _one(
        cursor,
        "SELECT COALESCE(SUM(energy_kwh), 0) AS kwh FROM charging_session "
        "WHERE request_id = %s AND end_time IS NOT NULL",
        (request_id,),
    )["kwh"]
    delivered = Decimal(closed)
    is_open = session is not None and session["end_time"] is None and status == "CHARGING"
    if is_open:
        live, _cost = _session_energy(cursor, request, session, at)
        delivered += live
    soc_start = session["soc_start"] if session is not None else request["soc_now"]
    if session is not None and not is_open and session["soc_end"] is not None:
        soc = Decimal(session["soc_end"])
    else:
        soc = _soc_after(request, soc_start, delivered) if delivered else Decimal(soc_start)
    current = _one(
        cursor,
        "SELECT COALESCE(SUM(power_kw), 0) AS kw FROM schedule WHERE request_id = %s AND is_active "
        "AND slot_start <= %s AND slot_start + INTERVAL '15 minutes' > %s",
        (request_id, at, at),
    )["kw"]
    finish = None
    if status in _ACTIVE_STATUSES:
        finish = _one(
            cursor,
            "SELECT MAX(slot_start) + INTERVAL '15 minutes' AS finish FROM schedule "
            "WHERE request_id = %s AND is_active AND slot_start + INTERVAL '15 minutes' > %s",
            (request_id, at),
        )["finish"]
    needed = Decimal(request["energy_needed_kwh"])
    return {
        "request_id": int(request_id),
        "status": status,
        "session_id": int(session["session_id"]) if session is not None else None,
        "session_status": session["status"] if session is not None else None,
        "port_id": int(session["port_id"]) if session is not None and session["port_id"] is not None else None,
        "port_code": session["port_code"] if session is not None else None,
        "start_time": iso(session["start_time"]) if session is not None else None,
        "end_time": iso(session["end_time"]) if session is not None else None,
        "stop_reason": session["stop_reason"] if session is not None else None,
        "arrival_time": iso(request["arrival_time"]),
        "departure_time": iso(request["departure_time"]),
        "energy_needed_kwh": float(needed),
        "energy_delivered_kwh": float(delivered.quantize(KWH)),
        "remaining_kwh": float(max(Decimal(0), needed - delivered).quantize(KWH)),
        "soc_start": float(soc_start),
        "soc_estimated": float(soc),
        "soc_target": float(request["soc_target"]),
        "power_kw": float(current) if is_open else 0.0,
        "estimated_finish_time": iso(finish),
        "time_remaining_minutes": (
            max(0, int((finish - at).total_seconds() // 60)) if finish is not None else 0
        ),
        "is_simulated": True,
        "source": "SCHEDULE_ESTIMATE",
        "as_of": iso(at),
    }


def stop_sessions_at_station(cursor: Any, station_id: int, *, at: datetime | None = None) -> list[int]:
    """ADMIN hủy duyệt trạm: dừng mọi request CHARGING ở trạm (``STATION_UNAVAILABLE``).

    Ghi kWh đã nạp ước tính, đóng phiên, thông báo. Route tự xếp job tối ưu lại cho cụm.
    """
    rows = _all(
        cursor,
        "SELECT request_id FROM charging_request WHERE station_id = %s AND status = 'CHARGING' "
        "ORDER BY request_id",
        (station_id,),
    )
    return [
        transition(cursor, int(row["request_id"]), "STATION_UNAVAILABLE", at=at, enqueue=False).request_id
        for row in rows
    ]


# --------------------------------------------------------------------------- worker

@dataclass
class SweepReport:
    at: datetime
    done: list[int] = field(default_factory=list)
    no_show: list[int] = field(default_factory=list)
    expired: list[int] = field(default_factory=list)
    energy_updated: int = 0
    job_ids: dict[int, int] = field(default_factory=dict)
    walkin_held: list[int] = field(default_factory=list)


def grace_period(minutes: int | None = None) -> timedelta:
    if minutes is None:
        minutes = int(os.getenv("NO_SHOW_GRACE_MINUTES", str(DEFAULT_GRACE_MINUTES)))
    return timedelta(minutes=max(0, int(minutes)))


_OPEN_SESSIONS = """
    SELECT cs.session_id, cs.start_time, cs.soc_start, cs.energy_kwh,
           cr.request_id, cr.cluster_id, cr.energy_needed_kwh
    FROM charging_session cs
    JOIN charging_request cr ON cr.request_id = cs.request_id
    WHERE cs.status = 'IN_PROGRESS' AND cs.end_time IS NULL
"""


def simulate_energy(cursor: Any, now: datetime) -> int:
    """Simulator: ghi ``energy_kwh`` của phiên đang mở theo các slot lịch **đã xong**.

    Chỉ tính tới mốc slot hiện tại: slot 0 đang chạy được AI đóng băng và vẫn nằm trong
    phần còn lại của snapshot (``energy_delivered_kwh`` không được đếm nó hai lần).
    """
    rows = _all(cursor, _OPEN_SESSIONS + " FOR UPDATE OF cs SKIP LOCKED", ())
    for row in rows:
        energy, cost = _session_energy(cursor, row, row, floor_slot(now))
        cursor.execute(
            "UPDATE charging_session SET energy_kwh = %s, cost_energy_vnd = %s, is_simulated = TRUE "
            "WHERE session_id = %s",
            (energy, cost, row["session_id"]),
        )
    return len(rows)


def _sweep_event(cursor: Any, request: Mapping[str, Any], now: datetime, grace: timedelta) -> str | None:
    status = str(request["status"])
    walkin_status = request.get("walkin_status")
    if (walkin_status == "HELD" and status in {"PENDING", *_BOOKED}
            and min(request["hold_expires_at"], request["departure_time"]) <= now):
        return "HOLD_EXPIRED"
    if status == "PENDING":
        return "EXPIRE" if request["departure_time"] <= now else None
    if status in _BOOKED:
        # Walk-in còn trong hàng chờ ảo đang đợi cổng, không phải vắng mặt: chỉ đóng khi tới giờ rời.
        if walkin_status == "WAITING":
            due = request["departure_time"]
        else:
            due = min(request["arrival_time"] + grace, request["departure_time"])
        return "NO_SHOW" if due <= now else None
    if status != "CHARGING":
        return None
    if request["departure_time"] <= now:
        return "DEPARTURE_REACHED"
    session = _one(cursor, _OPEN_SESSIONS + " AND cs.request_id = %s", (request["request_id"],))
    if session is None:
        return None
    delivered, _cost = _session_energy(cursor, session, session, now)
    earlier = _one(
        cursor,
        "SELECT COALESCE(SUM(energy_kwh), 0) AS kwh FROM charging_session "
        "WHERE request_id = %s AND session_id <> %s",
        (request["request_id"], session["session_id"]),
    )["kwh"]
    needed = Decimal(request["energy_needed_kwh"]) - Decimal(earlier)
    return "ENERGY_DELIVERED" if delivered >= needed - KWH else None


def sweep(now: datetime | None = None, *, grace_minutes: int | None = None) -> SweepReport:
    """Một lượt quét (worker gọi mỗi phút), một transaction ngắn:

    1. simulator cập nhật ``energy_kwh`` của phiên đang mở;
    2. CHARGING quá giờ rời → DONE (``DEPARTURE_REACHED``); đủ điện → DONE (``ENERGY_DELIVERED``);
    3. SCHEDULED/CONFIRMED quá ``arrival + grace`` (hoặc tới giờ rời) chưa check-in → NO_SHOW;
       walk-in đang chờ chỉ khi tới giờ rời; walk-in được giữ cổng quá ``hold_expires_at`` →
       NO_SHOW (``HOLD_EXPIRED``, cổng sang người kế tiếp);
    4. PENDING tới giờ rời mà chưa có lịch → FAILED;
    5. cấp cổng rảnh cho người chờ walk-in ở mọi trạm.

    Request bị khóa bởi route khác được bỏ qua (SKIP LOCKED), lượt sau xử lý. Mỗi cụm có slot
    được nhả nhận một job ``SWEEP``.
    """
    grace = grace_period(grace_minutes)
    with transaction() as connection, dict_cursor(connection) as cursor:
        now = now or db_now(cursor)
        report = SweepReport(at=now)
        report.energy_updated = simulate_energy(cursor, now)
        candidates = _all(
            cursor,
            """
            SELECT request_id, cluster_id, status, arrival_time, departure_time, energy_needed_kwh,
                   walkin_status, hold_expires_at
            FROM charging_request
            WHERE status = 'CHARGING'
               OR (status IN ('SCHEDULED', 'CONFIRMED')
                   AND LEAST(arrival_time + %s, departure_time) <= %s)
               OR (status = 'PENDING' AND departure_time <= %s)
               OR (walkin_status = 'HELD' AND status IN ('PENDING', 'SCHEDULED', 'CONFIRMED')
                   AND hold_expires_at <= %s)
            ORDER BY request_id
            FOR UPDATE SKIP LOCKED
            """,
            (grace, now, now, now),
        )
        freed: dict[int, list[int]] = {}
        buckets = {"NO_SHOW": report.no_show, "HOLD_EXPIRED": report.no_show, "EXPIRE": report.expired}
        for candidate in candidates:
            event = _sweep_event(cursor, candidate, now, grace)
            if event is None:
                continue
            cursor.execute("SAVEPOINT sweep_item")
            try:
                result = transition(cursor, int(candidate["request_id"]), event, at=now, enqueue=False)
            except Exception:  # noqa: BLE001 - một request hỏng không chặn cả lượt quét
                cursor.execute("ROLLBACK TO SAVEPOINT sweep_item")
                logger.exception("Sweeper: không áp được %s cho request %s", event, candidate["request_id"])
                continue
            cursor.execute("RELEASE SAVEPOINT sweep_item")
            buckets.get(event, report.done).append(result.request_id)
            if result.freed_slots:
                freed.setdefault(result.cluster_id, []).append(result.request_id)
        for cluster_id, request_ids in sorted(freed.items()):
            report.job_ids[cluster_id] = enqueue_optimization(
                cursor, cluster_id, "SWEEP", request_ids=request_ids,
            )
        # Cổng rảnh vì lý do khác (đổi lịch, sửa xong cổng): cấp cho người chờ walk-in.
        report.walkin_held = walkin.promote_all(cursor, at=now)
    return report


def enqueue_periodic(now: datetime | None = None) -> dict[int, int]:
    """Job ``PERIODIC`` (MPC mỗi 15'): một lần mỗi slot cho mỗi cụm có request còn hoạt động.

    Chống trùng bằng ``outbox_event.dedupe_key = PERIODIC:<cụm>:<mốc slot>`` nên nhiều worker
    gọi cùng lúc vẫn chỉ ra một event. Trả ``{cluster_id: job_id}`` của các cụm vừa xếp.
    """
    jobs: dict[int, int] = {}
    with transaction() as connection, dict_cursor(connection) as cursor:
        now = now or db_now(cursor)
        slot = floor_slot(now)
        clusters = _all(
            cursor,
            """
            SELECT DISTINCT cr.cluster_id FROM charging_request cr
            JOIN grid_cluster gc ON gc.cluster_id = cr.cluster_id
            WHERE cr.status IN ('PENDING', 'SCHEDULED', 'CONFIRMED', 'CHARGING')
              AND cr.departure_time > %s AND gc.status = 'ACTIVE'
            ORDER BY cr.cluster_id
            """,
            (now,),
        )
        for row in clusters:
            cluster_id = int(row["cluster_id"])
            event = _one(
                cursor,
                """
                INSERT INTO outbox_event (
                    cluster_id, aggregate_type, aggregate_id, event_type, payload_json, dedupe_key
                ) VALUES (%s, 'GRID_CLUSTER', %s, 'PERIODIC', %s::jsonb, %s)
                ON CONFLICT (dedupe_key) DO NOTHING
                RETURNING event_id
                """,
                (cluster_id, cluster_id,
                 json.dumps({"cluster_id": cluster_id, "trigger_type": "PERIODIC", "slot_start": iso(slot)}),
                 f"PERIODIC:{cluster_id}:{slot.isoformat()}"),
            )
            if event is not None:
                jobs[cluster_id] = enqueue_optimization(
                    cursor, cluster_id, "PERIODIC", event_id=int(event["event_id"]),
                )
    return jobs
