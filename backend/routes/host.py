"""Host station and port management with owner-scoped queries."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, time, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from backend import audit, host_report, schedule_scope, tariff_book
from backend.clock import SLOT, vn_iso
from backend.errors import api_error
from backend.jobs import enqueue_optimization, queued_fields
from backend.auth import AuthUser, require_roles
from backend.db import connect, dict_cursor, transaction
from backend.station_lifecycle import MAX_STATION_POWER_KW, StationEdit, edit_station, set_station_status


router = APIRouter(prefix="/api/v1/host", tags=["Host Portal"])
Connector = Literal["CCS2", "Type2", "CHAdeMO", "AC_HOME"]
ControlType = Literal["CONTINUOUS", "ON_OFF_SWITCH"]


def _value(row, name: str, index: int):
    return row[name] if isinstance(row, Mapping) else row[index]


class HostStationCreate(BaseModel):
    cluster_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=100)
    address: str = Field(min_length=1)
    province: str = Field(min_length=1, max_length=50)
    area_label: str | None = Field(default=None, max_length=50)
    supported_vehicle_type: Literal["ALL", "CAR", "MOTORBIKE"] = "ALL"
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    open_time: time = time(0)
    close_time: time = time(0)
    is_24h: bool = True
    station_power_kw: float = Field(gt=0, le=MAX_STATION_POWER_KW)
    service_fee_vnd: float = Field(default=0, ge=0, le=10_000_000)

    @field_validator("name", "address", "province")
    @classmethod
    def validate_nonblank_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value

    @model_validator(mode="after")
    def validate_station_hours_and_location(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat and lng must be supplied together")
        if not self.is_24h and self.open_time == self.close_time:
            raise ValueError("non-24h station open_time and close_time must differ")
        return self


class HostPortCreate(BaseModel):
    port_code: str = Field(min_length=1, max_length=20)
    connector_type: Connector
    control_type: ControlType
    min_power_kw: float = Field(default=0, ge=0, le=100_000)
    max_power_kw: float = Field(gt=0, le=100_000)

    @field_validator("port_code")
    @classmethod
    def validate_port_code(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("port_code must not be blank")
        return value

    @model_validator(mode="after")
    def validate_power(self):
        if self.min_power_kw > self.max_power_kw:
            raise ValueError("min_power_kw must be <= max_power_kw")
        if self.control_type == "ON_OFF_SWITCH" and self.min_power_kw != self.max_power_kw:
            raise ValueError("ON_OFF_SWITCH requires min_power_kw == max_power_kw")
        return self


class PortStatusPatch(BaseModel):
    status: Literal["ACTIVE", "MAINTENANCE", "OFFLINE"]
    # Thời điểm dự kiến cổng hoạt động lại; chỉ dùng khi MAINTENANCE/OFFLINE, phải có múi giờ.
    expected_back_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_expected_back_at(self):
        if self.expected_back_at is None:
            return self
        if self.status == "ACTIVE":
            raise ValueError("expected_back_at chỉ dùng khi cổng MAINTENANCE hoặc OFFLINE")
        if self.expected_back_at <= datetime.now(timezone.utc):
            raise ValueError("expected_back_at phải ở tương lai")
        return self


@router.get("/stations")
def get_host_stations(user: AuthUser = Depends(require_roles("HOST"))):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu trạm. Vui lòng thử lại sau.") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT s.station_id, s.cluster_id, s.name, s.address, s.province, s.area_label,
                       s.status, s.verified, s.lat, s.lng, s.station_power_kw,
                       s.supported_vehicle_type, s.is_24h,
                       to_char(s.open_time, 'HH24:MI') AS open_time,
                       to_char(s.close_time, 'HH24:MI') AS close_time,
                       s.service_fee_vnd, s.max_session_minutes, s.field_sources,
                       to_char(
                           s.expected_back_at AT TIME ZONE 'Asia/Ho_Chi_Minh',
                           'YYYY-MM-DD"T"HH24:MI:SS"+07:00"'
                       ) AS expected_back_at,
                       COALESCE(p.ports, '[]') AS ports
                FROM charging_station s
                LEFT JOIN LATERAL (
                    SELECT jsonb_agg(jsonb_build_object(
                        'port_id', port_id, 'port_code', port_code, 'connector_type', connector_type,
                        'control_type', control_type, 'status', status,
                        'min_power_kw', min_power_kw, 'max_power_kw', max_power_kw,
                        'source_type', source_type,
                        'expected_back_at', to_char(
                            expected_back_at AT TIME ZONE 'Asia/Ho_Chi_Minh',
                            'YYYY-MM-DD"T"HH24:MI:SS"+07:00"'
                        )
                    ) ORDER BY port_id) AS ports
                    FROM port
                    WHERE station_id = s.station_id
                ) p ON TRUE
                WHERE s.owner_id = %s
                ORDER BY s.station_id
                """,
                (user.user_id,),
            )
            rows = cursor.fetchall()
            return {"count": len(rows), "data": rows}
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tải được danh sách trạm.") from exc
    finally:
        connection.close()


@router.post("/stations", status_code=201)
def create_host_station(
    body: HostStationCreate,
    user: AuthUser = Depends(require_roles("HOST")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu trạm. Vui lòng thử lại sau.") from exc
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                cursor.execute(
                    "SELECT cluster_id FROM grid_cluster WHERE cluster_id = %s AND status = 'ACTIVE' FOR SHARE",
                    (body.cluster_id,),
                )
                if cursor.fetchone() is None:
                    raise api_error(404, "CLUSTER_NOT_FOUND", "Không tìm thấy cụm điều phối đang hoạt động.")
                cursor.execute(
                    """
                    INSERT INTO charging_station (
                        cluster_id, owner_id, name, address, province, area_label,
                        supported_vehicle_type, status, lat, lng, location,
                        open_time, close_time, is_24h, verified,
                        station_power_kw, service_fee_vnd, field_sources
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, 'PENDING', %s, %s,
                        CASE WHEN %s IS NULL THEN NULL
                             ELSE ST_SetSRID(ST_MakePoint(%s, %s), 4326) END,
                        %s, %s, %s, FALSE, %s, %s,
                        -- Chủ trạm tự khai các trường trong form: nhãn NHA_VAN_HANH.
                        '{"coordinates": "NHA_VAN_HANH", "open_hours": "NHA_VAN_HANH",
                          "station_power_kw": "NHA_VAN_HANH", "service_fee_vnd": "NHA_VAN_HANH"}'::jsonb
                    )
                    RETURNING station_id, status, verified
                    """,
                    (
                        body.cluster_id, user.user_id, body.name.strip(), body.address.strip(),
                        body.province.strip(), body.area_label, body.supported_vehicle_type,
                        # lat, lng (cột) · lat (CASE) · lng, lat (ST_MakePoint(x=lng, y=lat))
                        body.lat, body.lng, body.lat, body.lng, body.lat,
                        body.open_time, body.close_time, body.is_24h,
                        body.station_power_kw, body.service_fee_vnd,
                    ),
                )
                row = cursor.fetchone()
                created = {
                    "station_id": int(_value(row, "station_id", 0)),
                    "status": _value(row, "status", 1),
                    "verified": bool(_value(row, "verified", 2)),
                }
                audit.record(
                    cursor, user, "STATION_CREATED", "charging_station", created["station_id"],
                    new={**body.model_dump(), **created},
                )
                return created
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tạo được trạm.") from exc
    finally:
        connection.close()


def _with_job(payload: dict, job_id: int | None) -> dict:
    if job_id is None:
        return {**payload, "optimization_status": None, "job_id": None, "reoptimize": None}
    return {**payload, **queued_fields(job_id)}


@router.patch("/stations/{station_id}")
def edit_host_station(
    station_id: int,
    body: StationEdit,
    user: AuthUser = Depends(require_roles("HOST")),
):
    """HOST sửa trạm của mình; trạm REJECTED được gửi duyệt lại (PENDING)."""
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            station, job_id = edit_station(cursor, user, station_id, body, owner_id=user.user_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không cập nhật được trạm.") from exc
    return _with_job(station, job_id)


@router.patch("/stations/{station_id}/status")
def update_host_station_status(
    station_id: int,
    body: PortStatusPatch,
    user: AuthUser = Depends(require_roles("HOST")),
):
    """Đặt cả trạm ACTIVE / MAINTENANCE / OFFLINE (kèm ``expected_back_at`` khi không ACTIVE)."""
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            station, affected, job_id = set_station_status(
                cursor, user, station_id, body.status, body.expected_back_at, owner_id=user.user_id,
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không cập nhật được trạng thái trạm.") from exc
    return _with_job({**station, "affected_request_ids": affected}, job_id)


@router.post("/stations/{station_id}/ports", status_code=201)
def add_host_port(
    station_id: int,
    body: HostPortCreate,
    user: AuthUser = Depends(require_roles("HOST")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu trạm. Vui lòng thử lại sau.") from exc
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                cursor.execute(
                    "SELECT station_id FROM charging_station WHERE station_id = %s AND owner_id = %s FOR UPDATE",
                    (station_id, user.user_id),
                )
                if cursor.fetchone() is None:
                    raise api_error(404, "STATION_NOT_FOUND", "Không tìm thấy trạm sạc.")
                cursor.execute(
                    """
                    INSERT INTO port (station_id, port_code, connector_type, control_type, status,
                                      min_power_kw, max_power_kw, source_type)
                    VALUES (%s, %s, %s, %s, 'ACTIVE', %s, %s, 'REAL')
                    RETURNING port_id, status
                    """,
                    (
                        station_id, body.port_code.strip(), body.connector_type,
                        body.control_type, body.min_power_kw, body.max_power_kw,
                    ),
                )
                row = cursor.fetchone()
                created = {"port_id": int(_value(row, "port_id", 0)), "status": _value(row, "status", 1)}
                audit.record(
                    cursor, user, "PORT_CREATED", "port", created["port_id"],
                    new={**body.model_dump(), "station_id": station_id, **created},
                )
                return created
    except HTTPException:
        raise
    except Exception as exc:
        if getattr(exc, "pgcode", None) == "23505":
            raise api_error(409, "PORT_CODE_TAKEN", "Mã cổng đã tồn tại ở trạm này.") from exc
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không thêm được cổng.") from exc
    finally:
        connection.close()


@router.patch("/ports/{port_id}/status")
def update_host_port_status(
    port_id: int,
    body: PortStatusPatch,
    user: AuthUser = Depends(require_roles("HOST")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu trạm. Vui lòng thử lại sau.") from exc
    cluster_id = None
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                cursor.execute(
                    """
                    UPDATE port p SET status = %s, expected_back_at = %s
                    FROM charging_station s,
                         (SELECT port_id, status, expected_back_at FROM port WHERE port_id = %s FOR UPDATE) old
                    WHERE p.port_id = old.port_id AND p.station_id = s.station_id AND s.owner_id = %s
                    RETURNING p.port_id, p.status, p.expected_back_at, s.cluster_id,
                              old.status AS old_status, old.expected_back_at AS old_expected_back_at
                    """,
                    (body.status, body.expected_back_at, port_id, user.user_id),
                )
                row = cursor.fetchone()
                if row is None:
                    raise api_error(404, "PORT_NOT_FOUND", "Không tìm thấy cổng.")
                cluster_id = int(_value(row, "cluster_id", 3))
                status = _value(row, "status", 1)
                expected_back_at = _value(row, "expected_back_at", 2)
                audit.record(
                    cursor, user, "PORT_STATUS_CHANGED", "port", port_id,
                    old={"status": _value(row, "old_status", 4),
                         "expected_back_at": vn_iso(_value(row, "old_expected_back_at", 5))},
                    new={"status": status, "expected_back_at": vn_iso(expected_back_at)},
                )
                job_id = enqueue_optimization(
                    cursor, cluster_id, "PORT_RESTORED" if status == "ACTIVE" else "PORT_FAULT",
                )
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không cập nhật được trạng thái cổng.") from exc
    finally:
        connection.close()
    return {
        "port_id": port_id,
        "status": status,
        "expected_back_at": vn_iso(expected_back_at),
        **queued_fields(job_id),
    }


@router.get("/stations/{station_id}/schedule")
def get_host_station_schedule(
    station_id: int,
    user: AuthUser = Depends(require_roles("HOST")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu trạm. Vui lòng thử lại sau.") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                "SELECT station_id FROM charging_station WHERE station_id = %s AND owner_id = %s",
                (station_id, user.user_id),
            )
            if cursor.fetchone() is None:
                raise api_error(404, "STATION_NOT_FOUND", "Không tìm thấy trạm sạc.")
            cursor.execute(
                f"""
                SELECT sc.schedule_id, sc.request_id, sc.port_id, p.port_code, sc.slot_start,
                       sc.power_kw, sc.version, cr.status AS request_status
                FROM schedule sc
                JOIN port p ON p.port_id = sc.port_id
                JOIN charging_request cr ON cr.request_id = sc.request_id
                WHERE p.station_id = %s AND sc.is_active = TRUE
                  AND {schedule_scope.effective_slot("sc", "cr")}
                ORDER BY sc.slot_start, p.port_code, sc.request_id
                """,
                (station_id,),
            )
            rows = cursor.fetchall()
            slots = [
                {
                    "schedule_id": int(row["schedule_id"]),
                    "request_id": int(row["request_id"]),
                    "request_status": row.get("request_status"),
                    "port_id": int(row["port_id"]),
                    "port_code": row.get("port_code"),
                    "slot_start": row["slot_start"].isoformat(),
                    "slot_end": (row["slot_start"] + SLOT).isoformat(),
                    "power_kw": float(row["power_kw"]),
                    "version": int(row["version"]),
                }
                for row in rows
            ]
            return {"station_id": station_id, "slot_minutes": 15, "slots": slots}
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tải được lịch của trạm.") from exc
    finally:
        connection.close()


@router.get("/reports/monthly")
def get_host_monthly_report(
    station_id: int = Query(gt=0),
    month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    format: Literal["json", "csv"] = "json",
    user: AuthUser = Depends(require_roles("HOST")),
):
    """Báo cáo tháng của một trạm thuộc HOST (chỉ đọc); ``format=csv`` trả file CSV."""
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Cơ sở dữ liệu đang tạm không truy cập được.") from exc
    try:
        with dict_cursor(connection) as cursor:
            try:
                report = host_report.monthly(cursor, station_id, user.user_id, month)
            except tariff_book.TariffUnavailableError as exc:
                raise api_error(
                    409, "TARIFF_UNAVAILABLE", f"Không tính được tiền điện: {exc}",
                    station_id=station_id, month=month,
                ) from exc
    finally:
        connection.close()
    if report is None:
        raise api_error(404, "STATION_NOT_FOUND", "Không tìm thấy trạm sạc.", station_id=station_id)
    if format == "csv":
        filename = f"bao-cao-tram-{station_id}-{month}.csv"
        return Response(
            content="﻿" + host_report.to_csv(report),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return report
