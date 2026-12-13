# backend/routes/requests.py
import os
import hashlib
import json
from collections.abc import Mapping
from datetime import date as date_type, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator
import pandas as pd

try:
    from backend.auth import AuthUser, require_roles
    from backend.db import connect, dict_cursor
    from backend.clock import SLOT, SLOT_HOURS, SLOT_MINUTES, VN_TZ, vn_iso
    from backend.errors import api_error
    from backend.money import dec as money_dec, money, to_json
    from backend import commitment, tariff_book
    from backend.ai_contract import check_booking_feasibility, optimization_horizon, snapshot_soc_pct
    from backend.booking_validation import check_booking
    from backend.jobs import enqueue_optimization, job_for_request
    from backend import schedule_scope, walkin
except ModuleNotFoundError:  # Support `python backend/main.py` as well as package imports.
    from auth import AuthUser, require_roles
    from db import connect, dict_cursor
    from clock import SLOT, SLOT_HOURS, SLOT_MINUTES, VN_TZ, vn_iso
    from errors import api_error
    from money import dec as money_dec, money, to_json
    import commitment
    import tariff_book
    from ai_contract import check_booking_feasibility, optimization_horizon, snapshot_soc_pct
    from booking_validation import check_booking
    from jobs import enqueue_optimization, job_for_request
    import schedule_scope
    import walkin

router = APIRouter(prefix="/api/v1", tags=["User Requests & Stations"])

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.join(BASE_DIR, "data")


class BookingRequestSchema(BaseModel):
    user_id: int
    vehicle_id: int
    station_id: int
    arrival_time: datetime
    departure_time: datetime
    soc_now: float = Field(ge=0, lt=100)
    soc_target: float = Field(gt=0, le=100)
    idempotency_key: str = Field(min_length=1, max_length=100)
    # Tùy chọn "Làm tròn theo giờ" (EV-N06): khối sạc bắt đầu lúc :00, dài bội số 1 giờ.
    hourly_rounding: bool = False

    @model_validator(mode="after")
    def validate_booking(self):
        if self.soc_now >= self.soc_target:
            raise ValueError("soc_now must be less than soc_target")
        if self.arrival_time.tzinfo is None or self.departure_time.tzinfo is None:
            raise ValueError("arrival_time and departure_time must include a timezone")
        if self.departure_time <= self.arrival_time:
            raise ValueError("departure_time must be after arrival_time")
        return self


@router.get("/vehicle-models")
def get_vehicle_models():
    """Lấy danh mục 19 mẫu xe điện thực tế từ khảo sát của Ánh"""
    try:
        conn = connect()
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT model_id, brand, model_name, vehicle_type, connector_type,
                   battery_kwh, max_kw, max_ac_kw, max_dc_kw, standard_charger_kw, source_ref, data_note
            FROM vehicle_model
            ORDER BY model_id ASC;
        """)
        models = cur.fetchall()
        cur.close()
        conn.close()
        return {"status": "success", "count": len(models), "data": models}
    except Exception:
        # Fallback đọc từ file CSV đã làm sạch
        csv_path = os.path.join(DATA_DIR, "vehicle_model_cleaned.csv")
        if os.path.exists(csv_path):
            df = pd.read_csv(csv_path)
            return {"status": "success", "count": len(df), "data": df.to_dict("records")}
        raise api_error(500, "CATALOG_UNAVAILABLE", "Không thể truy vấn danh mục mẫu xe điện.")


@router.get("/tariffs")
def get_tariffs(
    cluster_id: Optional[int] = Query(default=None, gt=0),
    date: Optional[date_type] = None,
):
    """Biểu giá 24 giờ của một cụm trong một ngày, đọc từ tariff_window (TariffBook).

    Không có ``cluster_id`` thì dùng cụm ACTIVE có id nhỏ nhất; không có ``date`` thì
    dùng hôm nay theo giờ Việt Nam. ``data`` giữ dạng 24 dòng theo giờ (giá lấy ở HH:30),
    ``intervals`` là các khoảng giá liên tục chính xác tới từng phút.
    """
    day = date or datetime.now(VN_TZ).date()
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không kết nối được cơ sở dữ liệu biểu giá") from exc
    try:
        with dict_cursor(connection) as cursor:
            if cluster_id is None:
                cluster_id = tariff_book.default_cluster_id(cursor)
                if cluster_id is None:
                    raise api_error(404, "CLUSTER_NOT_FOUND", "Chưa có cụm điều phối nào đang hoạt động")
            elif not tariff_book.cluster_exists(cursor, cluster_id):
                raise api_error(404, "CLUSTER_NOT_FOUND", "Không tìm thấy cụm điều phối", cluster_id=cluster_id)
            start = datetime.combine(day, datetime.min.time(), VN_TZ)
            intervals = tariff_book.timeline(cursor, cluster_id, start, start + timedelta(days=1))
    except tariff_book.TariffUnavailableError as exc:
        raise api_error(409, "TARIFF_UNAVAILABLE", str(exc), cluster_id=cluster_id, date=day.isoformat()) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không đọc được biểu giá") from exc
    finally:
        connection.close()

    hourly = []
    for hour in range(24):
        sample = tariff_book.find(intervals, start + timedelta(hours=hour, minutes=30))
        hourly.append({
            "hour": hour,
            "start_time": f"{hour:02d}:00",
            "end_time": f"{hour + 1:02d}:00",
            "tariff_tier": sample.band,
            "vnd_per_kwh": float(sample.price_vnd_kwh),
        })
    rates: dict[str, float] = {}
    for interval in intervals:
        if interval.band is not None:
            rates.setdefault(interval.band, float(interval.price_vnd_kwh))
    return {
        "status": "success",
        "cluster_id": cluster_id,
        "date": day.isoformat(),
        "count": len(hourly),
        "data": hourly,
        "rates": rates,
        "intervals": [
            {
                "start_time": interval.start.isoformat(),
                "end_time": interval.end.isoformat(),
                "tariff_tier": interval.band,
                "vnd_per_kwh": float(interval.price_vnd_kwh),
            }
            for interval in intervals
        ],
    }


# Cột công khai của trạm (không lộ owner_id, ocpp_id, phone, osm_id, qa_notes, location).
_PUBLIC_STATION_COLUMNS = """
    s.station_id, s.cluster_id, s.name, s.address, s.province, s.area_label,
    s.supported_vehicle_type, s.status, s.verified, s.lat, s.lng,
    s.open_time, s.close_time, s.is_24h, s.station_power_kw, s.service_fee_vnd,
    s.price_override_vnd_kwh, s.max_session_minutes, s.rating, s.listed_network,
    s.listed_port_count, s.source_type, s.field_sources
"""

# Cổng theo trạm tại slot hiện tại: tổng, ACTIVE, ACTIVE và chưa có slot lịch active nào ở
# slot hiện tại (``free_ports``; có lọc đầu nối thì chỉ đếm cổng đúng đầu nối), đầu nối ACTIVE.
_PORT_SUMMARY = """
    LEFT JOIN LATERAL (
        SELECT count(*) AS port_count,
               count(*) FILTER (WHERE p.status = 'ACTIVE') AS active_ports,
               count(*) FILTER (
                   WHERE p.status = 'ACTIVE'
                     AND (%(connector)s IS NULL OR p.connector_type = %(connector)s)
                     AND NOT EXISTS (
                         SELECT 1 FROM schedule sc
                         JOIN charging_request busy ON busy.request_id = sc.request_id
                         WHERE sc.port_id = p.port_id AND sc.is_active AND sc.slot_start = %(slot)s
                           AND busy.status IN ('PENDING', 'SCHEDULED', 'CONFIRMED', 'CHARGING')
                     )
               ) AS free_ports,
               COALESCE(
                   array_agg(DISTINCT p.connector_type ORDER BY p.connector_type)
                       FILTER (WHERE p.status = 'ACTIVE'),
                   ARRAY[]::varchar[]
               ) AS connector_types
        FROM port p WHERE p.station_id = s.station_id
    ) ports ON TRUE
"""

ConnectorFilter = Literal["CCS2", "Type2", "CHAdeMO", "AC_HOME"]
VehicleTypeFilter = Literal["CAR", "MOTORBIKE"]


def _current_slot(now: datetime) -> datetime:
    return now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % SLOT_MINUTES)


def _add_current_price(cursor, stations: list[dict], now: datetime) -> None:
    """``current_price_vnd``: giá ghi đè của trạm nếu có, không thì giá biểu giá của cụm lúc này
    (TariffBook); biểu giá hở → ``None``. ``current_tariff_tier`` là bậc giá (``None`` khi ghi đè)."""
    by_cluster: dict[int, Optional[tariff_book.TariffInterval]] = {}
    for station in stations:
        override = station.get("price_override_vnd_kwh")
        cluster_id = station.get("cluster_id")
        interval = None
        if override is None and cluster_id is not None:
            if cluster_id not in by_cluster:
                try:
                    by_cluster[cluster_id] = tariff_book.price_at(cursor, int(cluster_id), now)
                except tariff_book.TariffUnavailableError:
                    by_cluster[cluster_id] = None
            interval = by_cluster[cluster_id]
        if override is not None:
            station["current_price_vnd"] = float(override)
            station["current_tariff_tier"] = None
        else:
            station["current_price_vnd"] = None if interval is None else float(interval.price_vnd_kwh)
            station["current_tariff_tier"] = None if interval is None else interval.band
        for name in ("port_count", "active_ports", "free_ports"):
            if name in station:
                station[name] = int(station[name] or 0)


@router.get("/stations")
def get_stations(
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    radius_km: float = Query(default=25.0, gt=0),
    connector_type: Optional[ConnectorFilter] = None,
    vehicle_type: Optional[VehicleTypeFilter] = None,
):
    """Trạm ACTIVE + verified (cụm ACTIVE) để đặt lịch, kèm số cổng trống và giá hiện tại.

    ``connector_type``: chỉ trạm có cổng ACTIVE đúng đầu nối; ``vehicle_type``: trạm nhận
    loại xe đó (ALL hoặc đúng loại). Có ``lat``/``lng`` thì lọc trong ``radius_km`` (PostGIS)
    và sắp theo ``distance_km``. Trạm PENDING/chưa xác minh không bao giờ được trả.
    DB lỗi → 503 ``DATABASE_UNAVAILABLE`` (không còn đọc CSV thay thế).
    """
    now = datetime.now(VN_TZ)
    params = {
        "connector": connector_type,
        "vehicle_type": vehicle_type,
        "slot": _current_slot(now),
        "lat": lat,
        "lng": lng,
        "radius_m": radius_km * 1000,
    }
    nearby = lat is not None and lng is not None
    distance = (
        ", ST_Distance(s.location, ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326)::geography)"
        " / 1000.0 AS distance_km"
        if nearby else ""
    )
    query = f"""
        SELECT {_PUBLIC_STATION_COLUMNS}, ports.port_count, ports.active_ports,
               ports.free_ports, ports.connector_types {distance}
        FROM charging_station s
        JOIN grid_cluster gc ON gc.cluster_id = s.cluster_id AND gc.status = 'ACTIVE'
        {_PORT_SUMMARY}
        WHERE s.status = 'ACTIVE' AND s.verified
          AND (%(connector)s IS NULL OR EXISTS (
              SELECT 1 FROM port p
              WHERE p.station_id = s.station_id AND p.status = 'ACTIVE' AND p.connector_type = %(connector)s
          ))
          AND (%(vehicle_type)s IS NULL
               OR COALESCE(s.supported_vehicle_type, 'ALL') IN ('ALL', %(vehicle_type)s))
    """
    if nearby:
        query += """
          AND s.location IS NOT NULL
          AND ST_DWithin(s.location, ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326)::geography, %(radius_m)s)
        ORDER BY distance_km ASC, s.station_id ASC
        """
    else:
        query += " ORDER BY s.station_id ASC"
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không kết nối được cơ sở dữ liệu trạm sạc") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(query, params)
            stations = [dict(row) for row in cursor.fetchall()]
            _add_current_price(cursor, stations, now)
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không đọc được danh sách trạm sạc") from exc
    finally:
        connection.close()
    return {"status": "success", "as_of": now.isoformat(), "count": len(stations), "data": stations}


@router.get("/stations/{station_id}")
def get_station_detail(station_id: int):
    """Chi tiết công khai của một trạm đã xác minh (cột tường minh) và danh sách cổng.

    Trạm chưa xác minh (PENDING, bị khóa) → 404 ``STATION_NOT_FOUND``.
    """
    now = datetime.now(VN_TZ)
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không kết nối được cơ sở dữ liệu trạm sạc") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                f"""
                SELECT {_PUBLIC_STATION_COLUMNS}, s.listed_max_port_kw, s.source_ref,
                       ports.port_count, ports.active_ports, ports.free_ports, ports.connector_types
                FROM charging_station s
                {_PORT_SUMMARY}
                WHERE s.station_id = %(station_id)s AND s.verified
                """,
                {"station_id": station_id, "connector": None, "slot": _current_slot(now)},
            )
            station = cursor.fetchone()
            if station is None:
                raise api_error(404, "STATION_NOT_FOUND", "Không tìm thấy trạm sạc", station_id=station_id)
            station = dict(station)
            cursor.execute(
                """
                SELECT port_id, port_code, connector_type, control_type, status,
                       min_power_kw, max_power_kw, expected_back_at, source_type
                FROM port WHERE station_id = %s ORDER BY port_code, port_id
                """,
                (station_id,),
            )
            station["ports"] = [dict(row) for row in cursor.fetchall()]
            _add_current_price(cursor, [station], now)
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tải được chi tiết trạm sạc") from exc
    finally:
        connection.close()
    for port in station["ports"]:
        port["expected_back_at"] = vn_iso(port["expected_back_at"])
    return {"status": "success", "data": station}


def _request_hash(req: BookingRequestSchema) -> str:
    """SHA-256 hex của payload đặt lịch đã chuẩn hóa (không gồm idempotency_key).

    Cùng thời điểm viết ở múi giờ khác nhau, hay SOC 20 và 20.0, cho cùng một hash.
    """
    canonical = {
        "user_id": req.user_id,
        "vehicle_id": req.vehicle_id,
        "station_id": req.station_id,
        "arrival_time": req.arrival_time.astimezone(timezone.utc).isoformat(),
        "departure_time": req.departure_time.astimezone(timezone.utc).isoformat(),
        "soc_now": f"{Decimal(str(req.soc_now)):.2f}",
        "soc_target": f"{Decimal(str(req.soc_target)):.2f}",
    }
    if req.hourly_rounding:  # Chỉ thêm khi bật để hash của request cũ (chưa có tùy chọn) không đổi.
        canonical["hourly_rounding"] = True
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _column(row, name: str, index: int):
    return row[name] if isinstance(row, Mapping) else row[index]


def _find_idempotent_request(cursor, user_id: int, idempotency_key: str):
    """Khóa theo (user_id, khóa) tới hết transaction rồi tìm request đã tạo bằng khóa này.

    Khóa advisory hai tham số (không gian khóa tách với khóa cụm một tham số) làm hai lần
    bấm đồng thời cùng khóa chạy tuần tự: lần sau thấy request của lần trước.
    """
    cursor.execute(
        "SELECT pg_advisory_xact_lock(hashtext('charging_request.idempotency'), hashtext(%s))",
        (f"{user_id}:{idempotency_key}",),
    )
    cursor.execute(
        """
        SELECT request_id, cluster_id, energy_needed_kwh, request_hash
        FROM charging_request
        WHERE user_id = %s AND idempotency_key = %s
        """,
        (user_id, idempotency_key),
    )
    return cursor.fetchone()


def _booking_response(request_id: int, job_id: int, feasibility: dict | None = None) -> JSONResponse:
    """202: request đã lưu và cụm đã vào hàng đợi; lịch đến sau qua ``GET /api/v1/jobs/{job_id}``.

    ``feasibility`` (EV-N06): ước lượng nhanh phần xe mới nhận được từ công suất còn dư và
    2–3 phương án khác; None khi AI lỗi hoặc quá hạn (đơn vẫn được nhận).
    """
    return JSONResponse(
        status_code=202,
        content={"request_id": request_id, "job_id": job_id, "status": "QUEUED", "feasibility": feasibility},
    )


def _check_horizon(req: BookingRequestSchema) -> datetime:
    """422 nếu khung sạc ra ngoài horizon 24 giờ; trả ``horizon_end``."""
    horizon_start, horizon_end = optimization_horizon()
    if (
        req.arrival_time < horizon_start
        or req.arrival_time >= horizon_end
        or req.departure_time > horizon_end
    ):
        raise api_error(
            422, "OUTSIDE_HORIZON",
            "Chỉ nhận đặt lịch có toàn bộ khung sạc trong vòng 24 giờ tới; "
            f"horizon tối ưu hiện tại kết thúc lúc {horizon_end.isoformat(timespec='minutes')}.",
            horizon_start=horizon_start.isoformat(), horizon_end=horizon_end.isoformat(),
        )
    return horizon_end


def _validate_new_booking(connection, req: BookingRequestSchema, horizon_end: datetime) -> None:
    """Bốn điều kiện đầu nối/loại xe/giờ mở cửa/thời gian đỗ (422 có gợi ý, ticket 13).

    Chạy trong cùng transaction với việc lưu (không mượn thêm kết nối từ pool), trước khi ghi
    request và xếp job: lỗi trả đồng bộ, không có 202.
    """
    with dict_cursor(connection) as cursor:
        check_booking(
            cursor,
            user_id=req.user_id,
            vehicle_id=req.vehicle_id,
            station_id=req.station_id,
            arrival=req.arrival_time,
            departure=req.departure_time,
            horizon_end=horizon_end,
        )


@router.post("/requests", status_code=202)
def create_booking_request(
    req: BookingRequestSchema,
    user: AuthUser = Depends(require_roles("USER")),
):
    """Lưu request PENDING + outbox NEW_BOOKING + xếp job của cụm trong một transaction → 202.

    Phản hồi ``{request_id, job_id, status: "QUEUED"}``; worker tối ưu cụm (gộp mọi request
    đang chờ của cụm vào một job), client polling ``GET /api/v1/jobs/{job_id}``.

    ``idempotency_key`` có phạm vi theo người dùng: gửi lại cùng khóa và cùng payload trả lại
    đúng phản hồi đầu (cùng ``request_id``/``job_id``, kể cả khi khung giờ đã ra khỏi horizon);
    cùng khóa nhưng payload khác → 422 ``IDEMPOTENCY_KEY_REUSED``.
    """
    request_id, cluster_id, job_id, _walk_in = _submit_booking(req, _request_hash(req), user)
    # Gọi sau khi transaction đã commit: snapshot chỉ đọc thấy request mới, không giữ khóa nào.
    feasibility = check_booking_feasibility(cluster_id, request_id)
    return _booking_response(request_id, job_id, feasibility)


class WalkInSchema(BaseModel):
    """Walk-in (quét QR tại trạm): như đặt lịch nhưng giờ đến là lúc gửi, do server đặt."""

    user_id: int
    vehicle_id: int
    station_id: int
    departure_time: datetime
    soc_now: float = Field(ge=0, lt=100)
    soc_target: float = Field(gt=0, le=100)
    idempotency_key: str = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_walk_in(self):
        if self.soc_now >= self.soc_target:
            raise ValueError("soc_now must be less than soc_target")
        if self.departure_time.tzinfo is None:
            raise ValueError("departure_time must include a timezone")
        return self


def _walk_in_hash(body: WalkInSchema) -> str:
    """Hash payload walk-in không gồm giờ đến: gửi lại muộn hơn vẫn là cùng một yêu cầu."""
    canonical = {
        "walk_in": True,
        "user_id": body.user_id,
        "vehicle_id": body.vehicle_id,
        "station_id": body.station_id,
        "departure_time": body.departure_time.astimezone(timezone.utc).isoformat(),
        "soc_now": f"{Decimal(str(body.soc_now)):.2f}",
        "soc_target": f"{Decimal(str(body.soc_target)):.2f}",
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@router.post("/requests/walk-in", status_code=202)
def create_walk_in_request(
    body: WalkInSchema,
    user: AuthUser = Depends(require_roles("USER")),
):
    """Walk-in: request với ``arrival_time`` = bây giờ, đi qua đúng đường ``POST /requests``
    (bốn điều kiện, idempotency, hàng đợi job), rồi vào hàng chờ ảo của trạm.

    202 ``{request_id, job_id, status: "QUEUED", walk_in: {...}}``; ``walk_in.state`` là
    ``HELD`` (cổng rảnh được giữ ``hold_minutes`` phút) hoặc ``WAITING`` (kèm ``position``,
    ``eta`` ước tính). Theo dõi tiếp qua ``GET /requests/{id}/walk-in`` hoặc SSE thông báo.
    """
    now = datetime.now(VN_TZ)
    if body.departure_time <= now:
        raise api_error(
            422, "DEPARTURE_IN_PAST", "Giờ rời phải sau thời điểm hiện tại.",
            departure_time=body.departure_time.isoformat(),
        )
    req = BookingRequestSchema(
        user_id=body.user_id, vehicle_id=body.vehicle_id, station_id=body.station_id,
        arrival_time=now, departure_time=body.departure_time, soc_now=body.soc_now,
        soc_target=body.soc_target, idempotency_key=body.idempotency_key,
    )
    request_id, _cluster_id, job_id, walk_in_state = _submit_booking(req, _walk_in_hash(body), user, walk_in_at=now)
    return JSONResponse(
        status_code=202,
        content=jsonable_encoder({"request_id": request_id, "job_id": job_id, "status": "QUEUED",
                                  "walk_in": walk_in_state}),
    )


@router.get("/requests/{request_id}/walk-in")
def get_walk_in_status(request_id: int, user: AuthUser = Depends(require_roles("USER"))):
    """Vị trí trong hàng chờ ảo, ETA ước tính, hoặc cổng đang được giữ của một walk-in."""
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Cơ sở dữ liệu tạm thời không phản hồi.") from exc
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                cursor.execute(
                    "SELECT 1 FROM charging_request WHERE request_id = %s AND user_id = %s AND is_walk_in",
                    (request_id, user.user_id),
                )
                if cursor.fetchone() is None:
                    raise api_error(404, "WALK_IN_NOT_FOUND", "Không tìm thấy yêu cầu walk-in.",
                                    request_id=request_id)
                result = walkin.state(cursor, request_id, at=datetime.now(VN_TZ))
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Cơ sở dữ liệu tạm thời không phản hồi.") from exc
    finally:
        connection.close()
    return {"request_id": request_id, "walk_in": result}


def _submit_booking(req: BookingRequestSchema, request_hash: str, user: AuthUser, *,
                    walk_in_at: datetime | None = None):
    """Đường đặt lịch duy nhất cho ``POST /requests`` và walk-in; trả (request_id, cluster_id, job_id, walk_in).

    ``walk_in_at``: giờ đến của walk-in; request mới được đưa vào hàng chờ của trạm trong cùng
    transaction, gửi lại cùng khóa trả trạng thái hàng chờ hiện tại.
    """
    if req.user_id != user.user_id:
        raise api_error(403, "FORBIDDEN", "Chỉ được tạo yêu cầu sạc cho tài khoản của chính mình.")
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu yêu cầu sạc. Vui lòng thử lại sau.") from exc
    walk_in_state = None
    try:
        with connection:
            with connection.cursor() as cursor:
                # Tra khóa trước khi kiểm horizon: gửi lại muộn vẫn nhận lại phản hồi cũ.
                existing = _find_idempotent_request(cursor, req.user_id, req.idempotency_key)
                if existing is not None:
                    if _column(existing, "request_hash", 3) != request_hash:
                        raise api_error(
                            422,
                            "IDEMPOTENCY_KEY_REUSED",
                            "Khóa idempotency này đã dùng cho một yêu cầu đặt lịch khác. "
                            "Hãy tạo khóa mới cho yêu cầu mới.",
                            idempotency_key=req.idempotency_key,
                        )
                    request_id = int(_column(existing, "request_id", 0))
                    cluster_id = int(_column(existing, "cluster_id", 1))
                    job_id = job_for_request(cursor, request_id)
                    if job_id is None:  # request tạo trước hàng đợi (ticket 10): xếp job mới
                        job_id = enqueue_optimization(
                            cursor, cluster_id, "NEW_BOOKING",
                            request_ids=[request_id],
                        )
                    if walk_in_at is not None:
                        walk_in_state = walkin.state(cursor, request_id, at=walk_in_at)
                else:
                    horizon_end = _check_horizon(req)
                    _validate_new_booking(connection, req, horizon_end)
                    request_id, cluster_id, _energy_needed_kwh, outbox_event_id = _insert_booking(
                        cursor, req, request_hash
                    )
                    job_id = enqueue_optimization(
                        cursor, cluster_id, "NEW_BOOKING",
                        request_ids=[request_id], event_id=outbox_event_id,
                    )
                    if walk_in_at is not None:
                        walk_in_state = walkin.enter(cursor, request_id, at=walk_in_at)
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(500, "REQUEST_CREATE_FAILED", "Không tạo được yêu cầu sạc.") from exc
    finally:
        connection.close()
    return request_id, cluster_id, job_id, walk_in_state


def _insert_booking(cursor, req: BookingRequestSchema, request_hash: str):
    """Kiểm tra xe/trạm/trùng giờ rồi ghi request PENDING + outbox NEW_BOOKING (cùng transaction)."""
    cursor.execute(
        """
        SELECT v.vehicle_id, v.user_id, vm.battery_kwh, vm.max_kw
        FROM vehicle v
        JOIN vehicle_model vm ON vm.model_id = v.model_id
        WHERE v.vehicle_id = %s AND v.user_id = %s AND v.archived_at IS NULL
        FOR UPDATE OF v
        """,
        (req.vehicle_id, req.user_id),
    )
    vehicle = cursor.fetchone()
    if vehicle is None:
        raise api_error(404, "VEHICLE_NOT_FOUND", "Không tìm thấy xe của tài khoản này.")
    battery_kwh = _column(vehicle, "battery_kwh", 2)
    max_kw = _column(vehicle, "max_kw", 3)

    cursor.execute(
        """
        SELECT s.station_id, s.cluster_id
        FROM charging_station s
        JOIN grid_cluster gc ON gc.cluster_id = s.cluster_id
        WHERE s.station_id = %s AND s.status = 'ACTIVE' AND gc.status = 'ACTIVE'
        """,
        (req.station_id,),
    )
    station = cursor.fetchone()
    if station is None:
        raise api_error(404, "STATION_NOT_FOUND", "Không tìm thấy trạm sạc đang hoạt động.")
    cluster_id = int(_column(station, "cluster_id", 1))

    cursor.execute(
        """
        SELECT request_id
        FROM charging_request
        WHERE vehicle_id = %s
          AND status NOT IN ('DONE', 'CANCELLED', 'NO_SHOW', 'FAILED')
          AND arrival_time < %s
          AND departure_time > %s
        LIMIT 1
        """,
        (req.vehicle_id, req.departure_time, req.arrival_time),
    )
    if cursor.fetchone() is not None:
        raise api_error(
            409, "VEHICLE_REQUEST_OVERLAP", "Xe này đã có yêu cầu sạc trùng khung giờ. Hãy sửa hoặc hủy yêu cầu cũ.",
            vehicle_id=req.vehicle_id,
        )

    soc_now = Decimal(str(req.soc_now))
    soc_target = Decimal(str(req.soc_target))
    eta = Decimal("0.90")
    cursor.execute(
        """
        INSERT INTO charging_request (
            user_id, vehicle_id, cluster_id, station_id, idempotency_key, request_hash,
            arrival_time, departure_time, soc_now, soc_target,
            battery_kwh_snapshot, max_kw_snapshot, eta, energy_needed_kwh, status,
            hourly_rounding
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            ((%s::numeric - %s::numeric) / 100 * %s::numeric) / %s::numeric,
            'PENDING', %s
        )
        RETURNING request_id, cluster_id, energy_needed_kwh
        """,
        (
            req.user_id,
            req.vehicle_id,
            cluster_id,
            req.station_id,
            req.idempotency_key,
            request_hash,
            req.arrival_time,
            req.departure_time,
            soc_now,
            soc_target,
            battery_kwh,
            max_kw,
            eta,
            soc_target,
            soc_now,
            battery_kwh,
            eta,
            req.hourly_rounding,
        ),
    )
    inserted = cursor.fetchone()
    request_id = int(_column(inserted, "request_id", 0))
    cluster_id = int(_column(inserted, "cluster_id", 1))
    energy_needed_kwh = _column(inserted, "energy_needed_kwh", 2)

    # dedupe_key UNIQUE toàn cục: gắn user_id để hai người dùng cùng khóa không đụng nhau.
    dedupe = "booking:" + hashlib.sha256(
        f"{req.user_id}:{req.idempotency_key}".encode("utf-8")
    ).hexdigest()
    cursor.execute(
        """
        INSERT INTO outbox_event (
            cluster_id, aggregate_type, aggregate_id, event_type, payload_json, dedupe_key
        ) VALUES (%s, 'CHARGING_REQUEST', %s, 'NEW_BOOKING', %s::jsonb, %s)
        RETURNING event_id
        """,
        (cluster_id, request_id, json.dumps({"request_id": request_id}), dedupe),
    )
    event_row = cursor.fetchone()
    return request_id, cluster_id, energy_needed_kwh, int(_column(event_row, "event_id", 0))


@router.get("/requests/me")
def get_my_requests(
    limit: int = Query(default=50, ge=1, le=200),
    user: AuthUser = Depends(require_roles("USER")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu yêu cầu sạc. Vui lòng thử lại sau.") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT r.request_id, r.station_id, s.name AS station_name, r.vehicle_id,
                       r.arrival_time, r.departure_time, r.status, r.created_at,
                       r.committed_kwh, r.commit_until
                FROM charging_request r
                LEFT JOIN charging_station s ON s.station_id = r.station_id
                WHERE r.user_id = %s
                ORDER BY r.created_at DESC, r.request_id DESC
                LIMIT %s
                """,
                (user.user_id, limit),
            )
            rows = cursor.fetchall()
            return {"count": len(rows), "data": rows}
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tải được danh sách yêu cầu sạc.") from exc
    finally:
        connection.close()


def _price_schedule(cursor, request_row, slot_rows, delivered_kwh):
    """Giá từng slot và tiền "sạc ngay" (mốc tham chiếu) theo biểu giá của cụm.

    Mốc tham chiếu: bắt đầu từ ``arrival_time``, công suất min(cổng được gán, xe),
    sạc liên tục tới khi đủ lượng điện thực sự được cấp (``energy_needed − shortfall``).
    Không có slot → không có mốc (``None``).
    """
    if not slot_rows:
        return [], Decimal(0), None
    cluster_id = int(request_row["cluster_id"])
    first_slot = slot_rows[0]["slot_start"]
    last_slot_end = slot_rows[-1]["slot_start"] + SLOT
    arrival = request_row.get("arrival_time") or first_slot
    reference_kw = tariff_book.charge_now_power(
        slot_rows[0].get("port_max_kw"), request_row.get("max_kw_snapshot"),
    )
    delivered_kwh = max(0.0, delivered_kwh)
    reference_end = tariff_book.charge_now_end(arrival, reference_kw, delivered_kwh)
    intervals = tariff_book.timeline(
        cursor,
        cluster_id,
        min(arrival, first_slot),
        max(last_slot_end, reference_end, arrival + SLOT),
    )

    slots = []
    total_cost = Decimal(0)
    now = datetime.now(VN_TZ)
    for row in slot_rows:
        slot_start = row["slot_start"].astimezone(VN_TZ)
        energy = money_dec(row["power_kw"]) * SLOT_HOURS
        price = tariff_book.find(intervals, slot_start)
        unit_price = price.price_vnd_kwh
        # Slot đã qua/đang chạy tính theo đơn giá chốt khi commit; slot tương lai theo giá hiện hành.
        if slot_start < now and row.get("unit_price_vnd") is not None:
            unit_price = money_dec(row["unit_price_vnd"])
        slot_cost = money(energy * unit_price)
        total_cost += slot_cost
        slots.append({
            "slot_start": slot_start.isoformat(),
            "slot_end": (slot_start + SLOT).isoformat(),
            "port_id": int(row["port_id"]),
            "port_code": row.get("port_code"),
            "power_kw": float(row["power_kw"]),
            "energy_kwh": round(float(energy), 4),
            "tariff_tier": price.band,
            "unit_price_vnd": float(unit_price),
            "slot_cost_vnd": float(slot_cost),
            "version": int(row["version"]),
        })

    reference_cost = tariff_book.charge_now_cost(intervals, arrival, reference_kw, delivered_kwh)
    return slots, total_cost, reference_cost


def _float_or_none(value):
    return None if value is None else float(value)


@router.get("/requests/{request_id}/schedule")
def get_request_schedule(
    request_id: int,
    user: AuthUser = Depends(require_roles("USER")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu yêu cầu sạc. Vui lòng thử lại sau.") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT cr.request_id, cr.status, cr.energy_needed_kwh, cr.shortfall_kwh,
                       cr.soc_now, cr.soc_target, cr.battery_kwh_snapshot, cr.eta,
                       cr.arrival_time, cr.departure_time, cr.max_kw_snapshot,
                       cr.station_id, cr.vehicle_id, cr.committed_kwh, cr.commit_until, cr.hourly_rounding,
                       COALESCE(cr.cluster_id, st.cluster_id) AS cluster_id,
                       solver.solver_status, solver.algorithm, solver.solve_ms,
                       solver.explanation, solver.expected_soc, solver.estimated_cost_vnd
                FROM charging_request cr
                LEFT JOIN charging_station st ON st.station_id = cr.station_id
                LEFT JOIN LATERAL (
                    SELECT run.status AS solver_status, run.algorithm, run.solve_ms,
                           rr.explanation, rr.expected_soc, rr.estimated_cost_vnd
                    FROM run_request rr
                    JOIN optimization_run run ON run.run_id = rr.run_id
                    WHERE rr.request_id = cr.request_id
                    ORDER BY run.started_at DESC, run.run_id DESC
                    LIMIT 1
                ) solver ON TRUE
                WHERE cr.request_id = %s AND cr.user_id = %s
                """,
                (request_id, user.user_id),
            )
            first = cursor.fetchone()
            if first is None:
                raise api_error(404, "REQUEST_NOT_FOUND", "Không tìm thấy yêu cầu sạc.")
            status = str(first["status"])
            if not schedule_scope.schedule_active(status):
                return _released_schedule(first)
            cursor.execute(
                f"""
                SELECT sc.port_id, sc.slot_start, sc.power_kw, sc.version, sc.unit_price_vnd,
                       p.max_power_kw AS port_max_kw, p.port_code
                FROM schedule sc
                JOIN charging_request cr ON cr.request_id = sc.request_id
                LEFT JOIN port p ON p.port_id = sc.port_id
                WHERE sc.request_id = %s AND sc.is_active = TRUE
                  AND {schedule_scope.effective_slot("sc", "cr")}
                ORDER BY sc.slot_start, sc.schedule_id
                """,
                (request_id,),
            )
            slot_rows = cursor.fetchall()
            if status == "DONE":
                return _done_schedule(cursor, first, slot_rows)
            return _planned_schedule(cursor, first, slot_rows)
    finally:
        connection.close()


def _request_fields(first) -> dict:
    return {
        "request_id": int(first["request_id"]),
        "status": first["status"],
        "cluster_id": int(first["cluster_id"]) if first.get("cluster_id") is not None else None,
        "station_id": first.get("station_id"),
        "vehicle_id": first.get("vehicle_id"),
        "arrival_time": vn_iso(first.get("arrival_time")),
        "departure_time": vn_iso(first.get("departure_time")),
        "soc_now": _float_or_none(first.get("soc_now")),
        "soc_target": _float_or_none(first.get("soc_target")),
        "slot_minutes": 15,
        "energy_needed_kwh": float(first.get("energy_needed_kwh") or 0.0),
        **commitment.fields(first.get("committed_kwh"), first.get("commit_until")),
        "hourly_rounding": bool(first.get("hourly_rounding") or False),
    }


def _figures(response: dict, summary: dict) -> dict:
    response.update(summary)
    response["summary"] = {**summary, "energy_needed_kwh": response["energy_needed_kwh"]}
    return response


def _fulfillment(energy_needed: float, shortfall: float) -> float:
    if energy_needed <= 0:
        return 100.0
    return round(max(0.0, min(100.0, (energy_needed - shortfall) / energy_needed * 100.0)), 1)


def _released_schedule(first) -> dict:
    response = _request_fields(first)
    response.update({"schedule_active": False, "figures_source": None, "slots": []})
    return _figures(response, {
        "estimated_cost_vnd": None,
        "reference_cost_vnd": None,
        "savings_vnd": None,
        "fulfillment_pct": None,
        "expected_soc": None,
        "shortfall_kwh": None,
    })


def _priced(cursor, first, slot_rows, delivered_kwh):
    try:
        return _price_schedule(cursor, first, slot_rows, delivered_kwh)
    except tariff_book.TariffUnavailableError as exc:
        raise api_error(409, "TARIFF_UNAVAILABLE", str(exc), request_id=int(first["request_id"])) from exc


def _done_schedule(cursor, first, slot_rows) -> dict:
    cursor.execute(
        """
        SELECT COUNT(*) AS sessions,
               COALESCE(SUM(energy_kwh), 0) AS energy_kwh,
               COALESCE(SUM(cost_energy_vnd), 0) AS cost_vnd,
               BOOL_OR(is_simulated) AS is_simulated,
               MIN(start_time) AS start_time,
               MAX(end_time) AS end_time,
               (ARRAY_AGG(soc_end ORDER BY end_time DESC NULLS LAST, session_id DESC))[1] AS soc_end,
               (ARRAY_AGG(stop_reason ORDER BY end_time DESC NULLS LAST, session_id DESC))[1] AS stop_reason
        FROM charging_session WHERE request_id = %s
        """,
        (int(first["request_id"]),),
    )
    session = cursor.fetchone()
    energy_needed = float(first.get("energy_needed_kwh") or 0.0)
    response = _request_fields(first)
    response.update({"schedule_active": False, "figures_source": "SESSION"})
    if not session or int(session["sessions"]) == 0:
        response["slots"] = []
        response["actual"] = None
        return _figures(response, {
            "estimated_cost_vnd": None,
            "reference_cost_vnd": None,
            "savings_vnd": None,
            "fulfillment_pct": None,
            "expected_soc": None,
            "shortfall_kwh": _float_or_none(first.get("shortfall_kwh")),
        })
    delivered = float(session["energy_kwh"])
    cost = money(session["cost_vnd"])
    slots, _plan_cost, reference_cost = _priced(cursor, first, slot_rows, delivered)
    shortfall = max(0.0, energy_needed - delivered)
    response["slots"] = slots
    response["actual"] = {
        "sessions": int(session["sessions"]),
        "energy_delivered_kwh": round(delivered, 4),
        "soc_end": _float_or_none(session["soc_end"]),
        "cost_energy_vnd": float(cost),
        "start_time": vn_iso(session["start_time"]),
        "end_time": vn_iso(session["end_time"]),
        "stop_reason": session["stop_reason"],
        "is_simulated": bool(session["is_simulated"]),
    }
    if first.get("solver_status") is not None:
        response["solver_status"] = first["solver_status"]
        response["algorithm"] = first.get("algorithm")
    return _figures(response, {
        "estimated_cost_vnd": None,
        "actual_cost_vnd": float(cost),
        "reference_cost_vnd": to_json(reference_cost),
        "savings_vnd": None if reference_cost is None else float(reference_cost - cost),
        "fulfillment_pct": _fulfillment(energy_needed, shortfall),
        "expected_soc": None,
        "soc_end": _float_or_none(session["soc_end"]),
        "energy_delivered_kwh": round(delivered, 4),
        "shortfall_kwh": round(shortfall, 4),
    })


def _planned_schedule(cursor, first, slot_rows) -> dict:
    energy_needed = float(first.get("energy_needed_kwh") or 0.0)
    shortfall = float(first.get("shortfall_kwh") or 0.0)
    slots, total_slot_cost, reference_cost = _priced(cursor, first, slot_rows, energy_needed - shortfall)

    expected_soc = None
    if first.get("expected_soc") is not None:
        expected_soc = float(first["expected_soc"])
    elif first.get("soc_target") is not None:
        soc_now = float(first.get("soc_now") or 0.0)
        soc_target = float(first["soc_target"])
        battery_kwh = float(first.get("battery_kwh_snapshot") or 0.0)
        if shortfall <= 0:
            expected_soc = soc_target
        elif battery_kwh > 0:
            delivered = max(0.0, energy_needed - shortfall)
            expected_soc = snapshot_soc_pct(soc_now, delivered, battery_kwh, first.get("eta"))

    estimated_cost = money(total_slot_cost)
    if not slots and first.get("estimated_cost_vnd") is not None:
        estimated_cost = money(first["estimated_cost_vnd"])
    response = _request_fields(first)
    response.update({"schedule_active": True, "figures_source": "SCHEDULE", "slots": slots})
    for field in ("solver_status", "algorithm", "solve_ms", "explanation"):
        if first.get(field) is not None:
            response[field] = first[field]
    return _figures(response, {
        "estimated_cost_vnd": float(estimated_cost),
        "reference_cost_vnd": to_json(reference_cost),
        "savings_vnd": None if reference_cost is None else float(reference_cost - estimated_cost),
        "fulfillment_pct": _fulfillment(energy_needed, shortfall),
        "expected_soc": round(expected_soc, 1) if expected_soc is not None else None,
        "shortfall_kwh": shortfall,
    })
