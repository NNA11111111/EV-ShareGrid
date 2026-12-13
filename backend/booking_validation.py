"""Bốn điều kiện đặt lịch kiểm trước khi lưu request (EV-T05, CLAUDE.md §4.1 bước 5).

1. Đầu nối: trạm có cổng cùng ``connector_type`` với mẫu xe, và ít nhất một cổng đó ACTIVE.
2. Loại xe: ``supported_vehicle_type`` của trạm là ALL hoặc đúng loại xe (CAR/MOTORBIKE).
3. Giờ mở cửa: toàn bộ ``[arrival, departure)`` nằm trong một khung mở cửa của trạm.
4. Thời gian đỗ: ``departure − arrival ≤ max_session_minutes``.

Vi phạm → ``BookingRejected`` (HTTP 422 theo hợp đồng lỗi chung) kèm ``suggestions``: trạm
thay thế thỏa cả bốn điều kiện cho đúng khung giờ đã chọn (gần trạm đã chọn trước), và với
lỗi giờ/thời gian đỗ thì thêm khung giờ thay thế ở chính trạm đó (trong horizon 24 giờ).

Không kiểm ở đây: chủ xe, trạm/cụm ACTIVE, trùng giờ cùng xe, idempotency — phần lưu request
vẫn kiểm (404/409/422 như trước). Xe hoặc trạm không tìm thấy thì bỏ qua để phần đó báo lỗi.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException

try:
    from backend.ai_contract import station_open_windows
    from backend.clock import SLOT, VN_TZ
    from backend.db import dict_cursor, transaction
    from backend.errors import api_error
except ModuleNotFoundError:  # `python backend/main.py`
    from ai_contract import station_open_windows
    from clock import SLOT, VN_TZ
    from db import dict_cursor, transaction
    from errors import api_error

MIN_WINDOW = SLOT
MAX_STATION_SUGGESTIONS = 3


class BookingRejected(HTTPException):
    """422 ``{"detail": {"code", "message", "details", "suggestions"}}``."""

    def __init__(self, code: str, message: str, details: dict, suggestions: list[dict]):
        super().__init__(
            status_code=422,
            detail={"code": code, "message": message, "details": details, "suggestions": suggestions},
        )


def validate_booking_request(req: Any, horizon_end: datetime) -> None:
    """Kiểm bốn điều kiện cho một ``BookingRequestSchema`` bằng một transaction đọc ngắn.

    DB không dùng được → 503 ``DATABASE_UNAVAILABLE``.
    """
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            check_booking(
                cursor,
                user_id=req.user_id,
                vehicle_id=req.vehicle_id,
                station_id=req.station_id,
                arrival=req.arrival_time,
                departure=req.departure_time,
                horizon_end=horizon_end,
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(
            503, "DATABASE_UNAVAILABLE", "Không kiểm tra được yêu cầu đặt lịch vì cơ sở dữ liệu không sẵn sàng",
        ) from exc


def check_booking(
    cursor: Any,
    *,
    user_id: int,
    vehicle_id: int,
    station_id: int,
    arrival: datetime,
    departure: datetime,
    horizon_end: datetime,
) -> None:
    """Ném ``BookingRejected`` ở điều kiện đầu tiên bị vi phạm (thứ tự như docstring module)."""
    vehicle = _vehicle(cursor, user_id, vehicle_id)
    station = _station(cursor, station_id)
    if vehicle is None or station is None:
        return
    arrival = arrival.astimezone(VN_TZ)
    departure = departure.astimezone(VN_TZ)
    connector = vehicle["connector_type"]
    vehicle_type = vehicle["vehicle_type"]
    ports = _ports(cursor, station_id)

    def reject(code: str, message: str, details: dict, *, time_window: bool = False):
        suggestions = []
        if time_window:
            window = suggest_time_window(station, arrival, departure, horizon_end)
            if window is not None:
                suggestions.append(window)
        suggestions += suggest_stations(
            cursor, station, connector=connector, vehicle_type=vehicle_type,
            arrival=arrival, departure=departure,
        )
        raise BookingRejected(code, message, details, suggestions)

    matching = [port for port in ports if port["connector_type"] == connector]
    if not matching:
        reject(
            "CONNECTOR_MISMATCH",
            f"Xe dùng đầu nối {connector} nhưng trạm {station['name']} không có cổng {connector}.",
            {
                "vehicle_connector": connector,
                "station_connectors": sorted({port["connector_type"] for port in ports}),
            },
        )
    if not any(port["status"] == "ACTIVE" for port in matching):
        reject(
            "PORT_UNAVAILABLE",
            f"Mọi cổng {connector} của trạm {station['name']} đang bảo trì hoặc ngoại tuyến.",
            {
                "vehicle_connector": connector,
                "ports": [
                    {"port_code": port["port_code"], "status": port["status"]} for port in matching
                ],
            },
        )
    supported = station["supported_vehicle_type"] or "ALL"
    if supported not in ("ALL", vehicle_type):
        kind = {"CAR": "ô tô", "MOTORBIKE": "xe máy"}
        reject(
            "VEHICLE_TYPE_MISMATCH",
            f"Trạm {station['name']} chỉ phục vụ {kind.get(supported, supported)}, "
            f"không nhận {kind.get(vehicle_type, vehicle_type)}.",
            {"vehicle_type": vehicle_type, "station_vehicle_type": supported},
        )
    if not is_open_for(station, arrival, departure):
        reject(
            "OUTSIDE_OPENING_HOURS",
            f"Trạm {station['name']} mở cửa {_hours_label(station)}; "
            "khung giờ đến–rời phải nằm trọn trong giờ mở cửa.",
            {
                "is_24h": bool(station["is_24h"]),
                "open_time": _hhmm(station["open_time"]),
                "close_time": _hhmm(station["close_time"]),
            },
            time_window=True,
        )
    limit = station["max_session_minutes"]
    requested = int((departure - arrival).total_seconds() // 60)
    if limit is not None and requested > limit:
        reject(
            "SESSION_TOO_LONG",
            f"Trạm {station['name']} cho đỗ sạc tối đa {limit} phút; yêu cầu dài {requested} phút.",
            {"max_session_minutes": int(limit), "requested_minutes": requested},
            time_window=True,
        )


def is_open_for(station: Mapping[str, Any], arrival: datetime, departure: datetime) -> bool:
    """``[arrival, departure)`` nằm trọn trong một khung mở cửa của trạm."""
    windows = station_open_windows(station, arrival, departure)
    return windows == [(arrival, departure)]


def suggest_time_window(
    station: Mapping[str, Any], arrival: datetime, departure: datetime, horizon_end: datetime
) -> dict | None:
    """Khung giờ gần nhất từ ``arrival`` mà trạm nhận được: bắt đầu ở khung mở cửa đầu tiên,
    dài tối đa bằng khung đã chọn, cắt theo giờ đóng cửa, ``max_session_minutes`` và horizon."""
    duration = departure - arrival
    limit = station["max_session_minutes"]
    for opening, closing in station_open_windows(station, arrival, horizon_end.astimezone(VN_TZ)):
        end = min(opening + duration, closing)
        if limit is not None:
            end = min(end, opening + timedelta(minutes=int(limit)))
        if end - opening >= MIN_WINDOW:
            return {
                "type": "TIME_WINDOW",
                "station_id": int(station["station_id"]),
                "arrival_time": opening.isoformat(),
                "departure_time": end.isoformat(),
            }
    return None


def suggest_stations(
    cursor: Any,
    station: Mapping[str, Any],
    *,
    connector: str,
    vehicle_type: str,
    arrival: datetime,
    departure: datetime,
) -> list[dict]:
    """Trạm ACTIVE + verified (cụm ACTIVE) khác trạm đã chọn, thỏa cả bốn điều kiện cho đúng
    khung giờ đã chọn; gần trạm đã chọn trước (khoảng cách đường tròn lớn theo lat/lng)."""
    cursor.execute(
        """
        SELECT s.station_id, s.cluster_id, s.name, s.address, s.lat, s.lng,
               s.is_24h, s.open_time, s.close_time, s.max_session_minutes,
               count(p.port_id) AS compatible_ports
        FROM charging_station s
        JOIN grid_cluster gc ON gc.cluster_id = s.cluster_id AND gc.status = 'ACTIVE'
        JOIN port p ON p.station_id = s.station_id
             AND p.connector_type = %s AND p.status = 'ACTIVE'
        WHERE s.status = 'ACTIVE' AND s.verified
          AND s.station_id <> %s
          AND COALESCE(s.supported_vehicle_type, 'ALL') IN ('ALL', %s)
        GROUP BY s.station_id
        """,
        (connector, station["station_id"], vehicle_type),
    )
    minutes = (departure - arrival).total_seconds() / 60
    candidates = []
    for row in cursor.fetchall():
        if row["max_session_minutes"] is not None and minutes > row["max_session_minutes"]:
            continue
        if not is_open_for(row, arrival, departure):
            continue
        candidates.append((_distance_km(station, row), int(row["station_id"]), row))
    candidates.sort(key=lambda item: (math.inf if item[0] is None else item[0], item[1]))
    return [
        {
            "type": "STATION",
            "station_id": station_id,
            "cluster_id": row["cluster_id"],
            "name": row["name"],
            "address": row["address"],
            "distance_km": None if distance is None else round(distance, 2),
            "connector_type": connector,
            "compatible_ports": int(row["compatible_ports"]),
        }
        for distance, station_id, row in candidates[:MAX_STATION_SUGGESTIONS]
    ]


def _vehicle(cursor, user_id: int, vehicle_id: int):
    cursor.execute(
        """
        SELECT vm.vehicle_type, vm.connector_type
        FROM vehicle v JOIN vehicle_model vm ON vm.model_id = v.model_id
        WHERE v.vehicle_id = %s AND v.user_id = %s AND v.archived_at IS NULL
        """,
        (vehicle_id, user_id),
    )
    return cursor.fetchone()


def _station(cursor, station_id: int):
    cursor.execute(
        """
        SELECT station_id, name, lat, lng, supported_vehicle_type,
               is_24h, open_time, close_time, max_session_minutes
        FROM charging_station
        WHERE station_id = %s AND status = 'ACTIVE'
        """,
        (station_id,),
    )
    return cursor.fetchone()


def _ports(cursor, station_id: int):
    cursor.execute(
        "SELECT port_code, connector_type, status FROM port WHERE station_id = %s ORDER BY port_code",
        (station_id,),
    )
    return cursor.fetchall()


def _distance_km(a: Mapping[str, Any], b: Mapping[str, Any]) -> float | None:
    if None in (a["lat"], a["lng"], b["lat"], b["lng"]):
        return None
    lat1, lng1, lat2, lng2 = (math.radians(float(v)) for v in (a["lat"], a["lng"], b["lat"], b["lng"]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def _hhmm(value) -> str | None:
    return None if value is None else value.strftime("%H:%M")


def _hours_label(station: Mapping[str, Any]) -> str:
    if station["is_24h"]:
        return "24 giờ"
    return f"{_hhmm(station['open_time'])}–{_hhmm(station['close_time'])}"
