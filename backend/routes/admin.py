"""Administrative cluster, tariff, and forecast endpoints (benchmark: ``admin_benchmark.py``)."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from ai_engine.schemas import (
    ForecastModel,
)
from backend.ai_contract import AIUpstreamError
from backend.clock import VN_TZ, vn_iso
from backend.errors import api_error
from backend.station_lifecycle import (
    StationEdit, dry_run_cluster_snapshot, edit_station, fail_requests_at_station, notify_station_owner,
)
from backend.jobs import enqueue_optimization, queued_fields
from backend import audit, forecast_pipeline, sessions, tariff_book
from backend.auth import AuthUser, require_roles
from backend.db import connect, dict_cursor, transaction


router = APIRouter(prefix="/api/v1/admin", tags=["Admin Portal"])
CLOCK_PATTERN = re.compile(r"^(?:(?:[01]\d|2[0-3]):[0-5]\d|24:00)$")


class ClusterPatch(BaseModel):
    """Sửa một phần cụm: chỉ trường có trong body được đổi (h3_index/centroid gửi null để xóa)."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    province: str | None = Field(default=None, min_length=1, max_length=50)
    grid_limit_kw: float | None = Field(default=None, gt=0, le=1_000_000)
    timezone: str | None = Field(default=None, max_length=50)
    status: Literal["ACTIVE", "INACTIVE"] | None = None
    h3_index: str | None = Field(default=None, max_length=20)
    centroid_lat: float | None = Field(default=None, ge=-90, le=90)
    centroid_lng: float | None = Field(default=None, ge=-180, le=180)

    @field_validator("name", "province")
    @classmethod
    def _nonblank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str | None) -> str | None:
        return None if value is None else _valid_timezone(value)

    @model_validator(mode="after")
    def _consistent(self):
        given = self.model_fields_set
        if not given:
            raise ValueError("gửi ít nhất một trường cần sửa")
        for name in ("name", "province", "grid_limit_kw", "timezone", "status"):
            if name in given and getattr(self, name) is None:
                raise ValueError(f"{name} không được null")
        if ("centroid_lat" in given) != ("centroid_lng" in given) or (
            (self.centroid_lat is None) != (self.centroid_lng is None)
        ):
            raise ValueError("centroid_lat and centroid_lng must be supplied together")
        return self


class StationVerifyPatch(BaseModel):
    verified: bool


class AdminForecastRun(BaseModel):
    cluster_id: int = Field(gt=0)
    horizon_hours: int = Field(default=24, ge=1, le=168)
    model: ForecastModel = ForecastModel.BEST
    # Mặc định chỉ dùng lượt check-in thật; bật lên thì kết quả mang nhãn SIMULATED.
    include_simulated: bool = False


class AdminForecastTrain(BaseModel):
    cluster_id: int = Field(gt=0)
    models: list[ForecastModel] = Field(
        default_factory=lambda: [ForecastModel.RANDOM_FOREST, ForecastModel.XGBOOST], min_length=1, max_length=3,
    )
    include_simulated: bool = False

    @field_validator("models")
    @classmethod
    def reject_best(cls, value: list[ForecastModel]) -> list[ForecastModel]:
        if ForecastModel.BEST in value:
            raise ValueError("models không nhận BEST")
        return value


class TariffWindowInput(BaseModel):
    day_type: Literal["MON_SAT", "SUNDAY", "HOLIDAY", "WEEKDAY", "WEEKEND"]
    band: Literal["OFF_PEAK", "NORMAL", "PEAK"]
    start_time: str
    end_time: str
    price_vnd_kwh: float = Field(ge=0, le=10_000_000)

    @field_validator("start_time", "end_time")
    @classmethod
    def validate_clock(cls, value: str) -> str:
        if not CLOCK_PATTERN.fullmatch(value):
            raise ValueError("time must use HH:MM from 00:00 through 24:00")
        return value


class TariffSet(BaseModel):
    tariffs: list[TariffWindowInput] = Field(min_length=2, max_length=100)
    # Ngày bắt đầu hiệu lực (giờ Việt Nam); bỏ trống = hôm nay. Không cho sửa quá khứ.
    valid_from: date | None = None


def _tariff_invalid(errors: list[str]) -> HTTPException:
    return api_error(422, "TARIFF_INVALID", "Biểu giá không hợp lệ: " + "; ".join(errors), {"errors": errors})


def _admin_rows(sql, params=()):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu quản trị. Vui lòng thử lại sau.") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tải được dữ liệu quản trị.") from exc
    finally:
        connection.close()


@router.get("/clusters")
def get_clusters(_admin: AuthUser = Depends(require_roles("ADMIN"))):
    rows = _admin_rows("""
        SELECT c.cluster_id, c.name, c.province, c.timezone, c.status, c.grid_limit_kw,
               c.grid_limit_source, COALESCE(t.tariffs, '[]') AS tariffs
        FROM grid_cluster c
        LEFT JOIN LATERAL (
            SELECT jsonb_agg(jsonb_build_object(
                'day_type', day_type, 'band', band, 'source_ref', source_ref,
                'start_time', left(start_time::text, 5), 'end_time', left(end_time::text, 5),
                'price_vnd_kwh', price_vnd_kwh
            ) ORDER BY day_type, start_time) AS tariffs
            FROM tariff_window
            WHERE cluster_id = c.cluster_id AND CURRENT_DATE BETWEEN valid_from AND valid_to
        ) t ON TRUE
        ORDER BY c.cluster_id
    """)
    return {"count": len(rows), "data": rows}


@router.get("/stations")
def get_admin_stations(
    status: Literal["PENDING", "ACTIVE", "MAINTENANCE", "OFFLINE"] | None = None,
    _admin: AuthUser = Depends(require_roles("ADMIN")),
):
    rows = _admin_rows("""
        SELECT s.station_id, s.cluster_id, s.name, s.address, s.province, s.lat, s.lng,
               s.status, s.verified, s.station_power_kw, s.is_24h,
               to_char(s.open_time, 'HH24:MI') AS open_time,
               to_char(s.close_time, 'HH24:MI') AS close_time, s.field_sources, s.source_type,
               c.name AS cluster_name, c.province AS cluster_province,
               c.grid_limit_kw AS cluster_grid_limit_kw,
               COALESCE(ports.port_count, 0) AS port_count,
               COALESCE(ports.active_port_count, 0) AS active_port_count
        FROM charging_station s
        LEFT JOIN grid_cluster c ON c.cluster_id = s.cluster_id
        LEFT JOIN LATERAL (
            SELECT COUNT(*) AS port_count,
                   COUNT(*) FILTER (WHERE p.status = 'ACTIVE') AS active_port_count
            FROM port p WHERE p.station_id = s.station_id
        ) ports ON TRUE
        WHERE (%s IS NULL OR s.status = %s)
        ORDER BY s.station_id
    """, (status, status))
    data = [{**row, "review_warnings": review_warnings(row)} for row in rows]
    return {"count": len(data), "data": data}


_PROVINCE_PREFIXES = ("thành phố ", "tp. ", "tp.", "tp ", "tỉnh ")


def _province_key(value) -> str:
    text = " ".join(str(value or "").lower().split())
    for prefix in _PROVINCE_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    return text


def _kw(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _kw_text(value: float) -> str:
    return f"{value:g}".replace(".", ",")


def review_warnings(station) -> list[dict]:
    warnings = []
    get = station.get
    if get("lat") is None or get("lng") is None:
        warnings.append({"code": "STATION_LOCATION_MISSING", "blocking": True,
                         "message": "Trạm cần có đủ vĩ độ và kinh độ trước khi duyệt."})
    power = _kw(get("station_power_kw"))
    if power <= 0:
        warnings.append({"code": "STATION_POWER_MISSING", "blocking": True,
                         "message": "Trạm chưa có trần công suất (0 kW): cần nhập trần trạm trước khi duyệt."})
    if get("active_port_count") is not None and int(get("active_port_count") or 0) == 0:
        warnings.append({"code": "STATION_NO_ACTIVE_PORT", "blocking": True,
                         "message": "Trạm chưa có cổng đang hoạt động: cần thêm cổng trước khi duyệt."})
    province, cluster_province = get("province"), get("cluster_province")
    if province and cluster_province and _province_key(province) != _province_key(cluster_province):
        warnings.append({"code": "PROVINCE_MISMATCH", "blocking": False,
                         "message": f"Trạm ở {province} nhưng cụm #{get('cluster_id')} thuộc {cluster_province}."})
    limit = _kw(get("cluster_grid_limit_kw"))
    if power > 0 and limit > 0 and power > limit:
        warnings.append({"code": "STATION_CAP_OVER_CLUSTER", "blocking": False,
                         "message": f"Trần trạm {_kw_text(power)} kW lớn hơn trần cụm {_kw_text(limit)} kW."})
    return warnings


@router.patch("/clusters/{cluster_id}")
def update_cluster(
    cluster_id: int,
    body: ClusterPatch,
    admin: AuthUser = Depends(require_roles("ADMIN")),
):
    """Sửa một phần thông tin cụm. Đổi trần cụm hoặc múi giờ của cụm ACTIVE → xếp job tối ưu lại;
    đổi tên/tỉnh/tọa độ thì không. Không cho ngừng cụm còn trạm ACTIVE hoặc request đang mở."""
    changes = body.model_dump(exclude_unset=True)
    job_id = None
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            cursor.execute(
                f"SELECT {', '.join(CLUSTER_COLUMNS)} FROM grid_cluster WHERE cluster_id = %s FOR UPDATE",
                (cluster_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise api_error(404, "CLUSTER_NOT_FOUND", "Không tìm thấy cụm điều phối.", {"cluster_id": cluster_id})
            before = _cluster_json(row)
            if "name" in changes and _cluster_name_taken(cursor, changes["name"], cluster_id):
                raise _cluster_name_conflict(changes["name"])
            if changes.get("status") == "INACTIVE" and before["status"] != "INACTIVE":
                _ensure_cluster_can_stop(cursor, cluster_id)
            assignments = ", ".join(f"{column} = %({column})s" for column in changes)
            cursor.execute(
                f"UPDATE grid_cluster SET {assignments} WHERE cluster_id = %(cluster_id)s "
                f"RETURNING {', '.join(CLUSTER_COLUMNS)}",
                {**changes, "cluster_id": cluster_id},
            )
            after = _cluster_json(cursor.fetchone())
            old, new = audit.changed(before, after)
            audit.record(cursor, admin, "CLUSTER_UPDATED", "grid_cluster", cluster_id, old=old, new=new)
            if after["status"] == "ACTIVE" and {"grid_limit_kw", "timezone"} & set(new):
                trigger = "GRID_LIMIT_CHANGED" if "grid_limit_kw" in new else "CLUSTER_UPDATED"
                job_id = enqueue_optimization(cursor, cluster_id, trigger)
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không cập nhật được cụm điều phối.") from exc
    if job_id is None:
        return {**after, "optimization_status": None, "job_id": None, "reoptimize": None}
    return {**after, **queued_fields(job_id)}


def _ensure_cluster_can_stop(cursor, cluster_id: int) -> None:
    cursor.execute(
        "SELECT station_id FROM charging_station WHERE cluster_id = %s AND status = 'ACTIVE' ORDER BY station_id",
        (cluster_id,),
    )
    station_ids = [int(row["station_id"]) for row in cursor.fetchall()]
    cursor.execute(
        """
        SELECT request_id FROM charging_request
        WHERE cluster_id = %s AND status IN ('PENDING', 'SCHEDULED', 'CONFIRMED', 'CHARGING')
        ORDER BY request_id
        """,
        (cluster_id,),
    )
    request_ids = [int(row["request_id"]) for row in cursor.fetchall()]
    if station_ids or request_ids:
        raise api_error(
            409, "CLUSTER_IN_USE",
            "Không thể ngừng cụm khi còn trạm đang hoạt động hoặc yêu cầu sạc đang mở.",
            {"cluster_id": cluster_id, "active_station_ids": station_ids, "open_request_ids": request_ids},
            ["Khóa hoặc đưa các trạm về bảo trì trước", "Chờ các yêu cầu đang mở kết thúc"],
        )


def _ensure_station_ready(cursor, station_id: int) -> None:
    cursor.execute(
        "SELECT station_power_kw, "
        "(SELECT COUNT(*) FROM port p WHERE p.station_id = %s AND p.status = 'ACTIVE') AS active_port_count "
        "FROM charging_station WHERE station_id = %s",
        (station_id, station_id),
    )
    readiness = cursor.fetchone() or {}
    for warning in review_warnings({**readiness, "lat": 0, "lng": 0}):
        if warning["blocking"]:
            raise api_error(409, warning["code"], warning["message"])


@router.patch("/stations/{station_id}/verify")
def verify_station(
    station_id: int,
    body: StationVerifyPatch,
    admin: AuthUser = Depends(require_roles("ADMIN")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu quản trị. Vui lòng thử lại sau.") from exc
    cluster_id = None
    affected: list[int] = []
    stopped: list[int] = []
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                cursor.execute(
                    "SELECT station_id, cluster_id, lat, lng, name, status, verified "
                    "FROM charging_station WHERE station_id = %s FOR UPDATE",
                    (station_id,),
                )
                station = cursor.fetchone()
                if station is None:
                    raise api_error(404, "STATION_NOT_FOUND", "Không tìm thấy trạm sạc.")
                if body.verified and (station["lat"] is None or station["lng"] is None):
                    raise api_error(409, "STATION_LOCATION_MISSING", "Trạm cần có đủ vĩ độ và kinh độ trước khi duyệt.")
                if body.verified:
                    _ensure_station_ready(cursor, station_id)
                cursor.execute(
                    "UPDATE charging_station SET verified = %s, status = %s, expected_back_at = NULL "
                    "WHERE station_id = %s RETURNING status",
                    (body.verified, "ACTIVE" if body.verified else "PENDING", station_id),
                )
                row = cursor.fetchone()
                cluster_id = int(station["cluster_id"])
                status = row["status"]
                if body.verified:
                    dry_run_cluster_snapshot(cursor, cluster_id, station_id, "duyệt trạm")
                else:
                    affected = fail_requests_at_station(
                        cursor, station_id, station["name"], "bị quản trị viên hủy duyệt",
                    )
                    stopped = sessions.stop_sessions_at_station(cursor, station_id)
                new_state = {"status": status, "verified": body.verified}
                if not body.verified:
                    new_state["affected_request_ids"] = affected
                    new_state["stopped_request_ids"] = stopped
                audit.record(
                    cursor, admin, "STATION_VERIFIED" if body.verified else "STATION_UNVERIFIED",
                    "charging_station", station_id,
                    old={"status": station.get("status"), "verified": station.get("verified")}, new=new_state,
                )
                job_id = enqueue_optimization(
                    cursor, cluster_id, "STATION_VERIFIED" if body.verified else "STATION_UNVERIFIED",
                )
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không cập nhật được trạng thái duyệt trạm.") from exc
    finally:
        connection.close()
    return {
        "station_id": station_id,
        "verified": body.verified,
        "status": status,
        "affected_request_ids": affected,
        "stopped_request_ids": stopped,
        **queued_fields(job_id),
    }


@router.patch("/stations/{station_id}")
def edit_any_station(
    station_id: int,
    body: StationEdit,
    admin: AuthUser = Depends(require_roles("ADMIN")),
):
    """ADMIN sửa thông tin trạm bất kỳ (ví dụ chỉnh trần công suất khi kiểm duyệt)."""
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            station, job_id = edit_station(cursor, admin, station_id, body)
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không cập nhật được trạm.") from exc
    if job_id is None:
        return {**station, "optimization_status": None, "job_id": None, "reoptimize": None}
    return {**station, **queued_fields(job_id)}


class StationModeration(BaseModel):
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("reason phải có ít nhất 3 ký tự")
        return value


def _lock_station_row(cursor, station_id: int):
    cursor.execute(
        """
        SELECT station_id, cluster_id, owner_id, name, status, verified
        FROM charging_station WHERE station_id = %s FOR UPDATE
        """,
        (station_id,),
    )
    station = cursor.fetchone()
    if station is None:
        raise api_error(404, "STATION_NOT_FOUND", "Không tìm thấy trạm sạc.", {"station_id": station_id})
    return station


@router.patch("/stations/{station_id}/reject")
def reject_station(
    station_id: int,
    body: StationModeration,
    admin: AuthUser = Depends(require_roles("ADMIN")),
):
    """Từ chối trạm đang chờ duyệt (PENDING → REJECTED) và báo HOST lý do. HOST sửa trạm
    (``PATCH /host/stations/{id}``) thì trạm quay lại PENDING để duyệt lại."""
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            station = _lock_station_row(cursor, station_id)
            if station["status"] != "PENDING":
                raise api_error(
                    409, "STATION_NOT_PENDING",
                    "Chỉ từ chối được trạm đang chờ duyệt; trạm đã hoạt động thì dùng khóa trạm.",
                    {"station_id": station_id, "status": station["status"]},
                )
            cursor.execute(
                "UPDATE charging_station SET status = 'REJECTED', verified = FALSE WHERE station_id = %s",
                (station_id,),
            )
            notify_station_owner(
                cursor, station["owner_id"], "STATION_REJECTED", "Trạm sạc chưa được duyệt",
                f"Trạm {station['name']} bị từ chối: {body.reason}. "
                "Hãy sửa thông tin trạm rồi gửi lại để quản trị viên duyệt.",
            )
            audit.record(
                cursor, admin, "STATION_REJECTED", "charging_station", station_id,
                old={"status": station["status"]}, new={"status": "REJECTED", "reason": body.reason},
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không từ chối được trạm.") from exc
    return {"station_id": station_id, "status": "REJECTED", "verified": False, "reason": body.reason}


@router.patch("/stations/{station_id}/lock")
def lock_station(
    station_id: int,
    body: StationModeration,
    admin: AuthUser = Depends(require_roles("ADMIN")),
):
    """Khóa trạm (mọi trạng thái → LOCKED): rút khỏi lập lịch, request đã đặt FAILED kèm
    thông báo, báo HOST lý do. Mở khóa = ``PATCH /admin/stations/{id}/verify`` ``verified=true``."""
    affected: list[int] = []
    job_id = None
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            station = _lock_station_row(cursor, station_id)
            if station["status"] == "LOCKED":
                raise api_error(409, "STATION_ALREADY_LOCKED", "Trạm đã bị khóa.", {"station_id": station_id})
            cursor.execute(
                """
                UPDATE charging_station SET status = 'LOCKED', verified = FALSE, expected_back_at = NULL
                WHERE station_id = %s
                """,
                (station_id,),
            )
            affected = fail_requests_at_station(cursor, station_id, station["name"], "bị quản trị viên khóa")
            notify_station_owner(
                cursor, station["owner_id"], "STATION_LOCKED", "Trạm sạc bị khóa",
                f"Trạm {station['name']} bị quản trị viên khóa: {body.reason}. "
                "Trạm ngừng nhận đặt lịch cho tới khi được duyệt lại.",
            )
            audit.record(
                cursor, admin, "STATION_LOCKED", "charging_station", station_id,
                old={"status": station["status"], "verified": station["verified"]},
                new={"status": "LOCKED", "verified": False, "reason": body.reason,
                     "affected_request_ids": affected},
            )
            if station["status"] == "ACTIVE":
                job_id = enqueue_optimization(cursor, int(station["cluster_id"]), "STATION_LOCKED")
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không khóa được trạm.") from exc
    result = {
        "station_id": station_id, "status": "LOCKED", "verified": False, "reason": body.reason,
        "affected_request_ids": affected,
    }
    if job_id is None:
        return {**result, "optimization_status": None, "job_id": None, "reoptimize": None}
    return {**result, **queued_fields(job_id)}


# --- Ticket 17: tạo cụm, nhật ký thao tác ----------------------------------------------------


def _valid_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("timezone phải là tên múi giờ IANA, ví dụ Asia/Ho_Chi_Minh") from exc
    return value


class ClusterCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    province: str = Field(min_length=1, max_length=50)
    grid_limit_kw: float = Field(gt=0, le=1_000_000)
    timezone: str = Field(default="Asia/Ho_Chi_Minh", max_length=50)
    status: Literal["ACTIVE", "INACTIVE"] = "ACTIVE"
    h3_index: str | None = Field(default=None, max_length=20)
    centroid_lat: float | None = Field(default=None, ge=-90, le=90)
    centroid_lng: float | None = Field(default=None, ge=-180, le=180)

    @field_validator("name", "province")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str) -> str:
        return _valid_timezone(value)

    @model_validator(mode="after")
    def _centroid_pair(self):
        if (self.centroid_lat is None) != (self.centroid_lng is None):
            raise ValueError("centroid_lat and centroid_lng must be supplied together")
        return self


CLUSTER_COLUMNS = (
    "cluster_id", "name", "province", "timezone", "status", "h3_index",
    "centroid_lat", "centroid_lng", "grid_limit_kw",
)


def _cluster_json(row) -> dict:
    result = {column: row[column] for column in CLUSTER_COLUMNS}
    result["cluster_id"] = int(result["cluster_id"])
    for column in ("centroid_lat", "centroid_lng", "grid_limit_kw"):
        if result[column] is not None:
            result[column] = float(result[column])
    return result


def _cluster_name_taken(cursor, name: str, except_id: int | None = None) -> bool:
    cursor.execute(
        "SELECT 1 FROM grid_cluster WHERE lower(name) = lower(%s) AND cluster_id IS DISTINCT FROM %s",
        (name, except_id),
    )
    return cursor.fetchone() is not None


def _cluster_name_conflict(name: str) -> HTTPException:
    return api_error(409, "CLUSTER_NAME_TAKEN", f"Đã có cụm tên \"{name}\".", {"name": name},
                     ["Đặt tên khác cho cụm"])


@router.post("/clusters", status_code=201)
def create_cluster(body: ClusterCreate, admin: AuthUser = Depends(require_roles("ADMIN"))):
    """Tạo cụm điều phối; ID lấy từ sequence (không đụng ID seed). Cụm mới chưa có biểu giá:
    đặt bằng ``PUT /admin/clusters/{id}/tariffs`` trước khi duyệt trạm trong cụm."""
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            if _cluster_name_taken(cursor, body.name):
                raise _cluster_name_conflict(body.name)
            cursor.execute(
                f"""
                INSERT INTO grid_cluster (name, province, timezone, status, h3_index,
                                          centroid_lat, centroid_lng, grid_limit_kw)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING {", ".join(CLUSTER_COLUMNS)}
                """,
                (body.name, body.province, body.timezone, body.status, body.h3_index,
                 body.centroid_lat, body.centroid_lng, body.grid_limit_kw),
            )
            created = _cluster_json(cursor.fetchone())
            audit.record(cursor, admin, "CLUSTER_CREATED", "grid_cluster", created["cluster_id"], new=created)
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tạo được cụm điều phối.") from exc
    return {**created, "tariff_configured": False}


@router.get("/audit-logs")
def get_audit_logs(
    actor_user_id: int | None = Query(default=None, gt=0),
    actor_role: Literal["ADMIN", "HOST"] | None = None,
    action: str | None = Query(default=None, max_length=50),
    entity_type: str | None = Query(default=None, max_length=50),
    entity_id: int | None = Query(default=None, gt=0),
    since: AwareDatetime | None = None,
    until: AwareDatetime | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    _admin: AuthUser = Depends(require_roles("ADMIN")),
):
    """Nhật ký thao tác, mới nhất trước; lọc theo người làm, hành động, đối tượng, thời gian."""
    where = """
        (%(actor_user_id)s::bigint IS NULL OR a.actor_user_id = %(actor_user_id)s)
        AND (%(actor_role)s::text IS NULL OR a.actor_role = %(actor_role)s)
        AND (%(action)s::text IS NULL OR a.action = %(action)s)
        AND (%(entity_type)s::text IS NULL OR a.entity_type = %(entity_type)s)
        AND (%(entity_id)s::bigint IS NULL OR a.entity_id = %(entity_id)s)
        AND (%(since)s::timestamptz IS NULL OR a.created_at >= %(since)s)
        AND (%(until)s::timestamptz IS NULL OR a.created_at < %(until)s)
    """
    params = {
        "actor_user_id": actor_user_id, "actor_role": actor_role, "action": action,
        "entity_type": entity_type, "entity_id": entity_id, "since": since, "until": until,
        "limit": limit, "offset": offset,
    }
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            cursor.execute(f"SELECT count(*) AS total FROM audit_log a WHERE {where}", params)
            total = int(cursor.fetchone()["total"])
            cursor.execute(
                f"""
                SELECT a.audit_id, a.created_at, a.actor_user_id, a.actor_role, a.actor_email,
                       u.full_name AS actor_name, a.action, a.entity_type, a.entity_id,
                       a.old_value, a.new_value
                FROM audit_log a
                LEFT JOIN app_user u ON u.user_id = a.actor_user_id
                WHERE {where}
                ORDER BY a.created_at DESC, a.audit_id DESC
                LIMIT %(limit)s OFFSET %(offset)s
                """,
                params,
            )
            rows = cursor.fetchall()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tải được nhật ký thao tác.") from exc
    data = [
        {
            **row,
            "audit_id": int(row["audit_id"]),
            "actor_user_id": int(row["actor_user_id"]),
            "entity_id": int(row["entity_id"]) if row["entity_id"] is not None else None,
            "created_at": vn_iso(row["created_at"]),
        }
        for row in rows
    ]
    return {"count": len(data), "total": total, "limit": limit, "offset": offset, "data": data}


def _tariffs_in_force(cursor, cluster_id: int, day: date) -> list[dict]:
    """Bộ khung giá của cụm đang hiệu lực vào ``day`` (để ghi "cũ" vào audit_log)."""
    cursor.execute(
        """
        SELECT day_type, band, left(start_time::text, 5) AS start_time,
               left(end_time::text, 5) AS end_time, price_vnd_kwh
        FROM tariff_window
        WHERE cluster_id = %s AND %s::date BETWEEN valid_from AND valid_to
        ORDER BY day_type, start_time
        """,
        (cluster_id, day),
    )
    return [{**row, "price_vnd_kwh": float(row["price_vnd_kwh"])} for row in cursor.fetchall()]


@router.put("/clusters/{cluster_id}/tariffs")
def replace_cluster_tariffs(
    cluster_id: int,
    body: TariffSet,
    admin: AuthUser = Depends(require_roles("ADMIN")),
):
    """Thay biểu giá của cụm từ ``valid_from`` (mặc định hôm nay) mà không xóa lịch sử.

    Dòng đã có hiệu lực trước ``valid_from`` được đóng ``valid_to = valid_from − 1`` (giữ
    lịch sử). Dòng có ``valid_from`` từ ngày đó trở đi (sửa lần hai trong ngày, bộ tương lai
    chưa từng áp dụng) bị xóa và thay bằng bộ mới.
    """
    today = datetime.now(VN_TZ).date()
    valid_from = body.valid_from or today
    errors = tariff_book.validate([item.model_dump() for item in body.tariffs])
    if valid_from < today:
        errors.append("Ngày hiệu lực không được ở quá khứ")
    if errors:
        raise _tariff_invalid(errors)
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu quản trị. Vui lòng thử lại sau.") from exc
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                cursor.execute("SELECT cluster_id FROM grid_cluster WHERE cluster_id = %s FOR UPDATE", (cluster_id,))
                if cursor.fetchone() is None:
                    raise api_error(404, "CLUSTER_NOT_FOUND", "Không tìm thấy cụm điều phối.")
                previous = _tariffs_in_force(cursor, cluster_id, valid_from)
                # Bộ có valid_from >= ngày hiệu lực mới (sửa lần hai cùng ngày, hoặc bộ
                # tương lai) bị thay hẳn: đóng nó sẽ để lại hàng valid_to < valid_from.
                cursor.execute(
                    "DELETE FROM tariff_window WHERE cluster_id = %s AND valid_from >= %s::date",
                    (cluster_id, valid_from),
                )
                replaced = cursor.rowcount
                cursor.execute(
                    """
                    UPDATE tariff_window SET valid_to = %s::date - 1
                    WHERE cluster_id = %s AND valid_to >= %s::date
                    """,
                    (valid_from, cluster_id, valid_from),
                )
                closed = cursor.rowcount
                for tariff in body.tariffs:
                    cursor.execute(
                        """
                        INSERT INTO tariff_window (
                            cluster_id, day_type, band, source_ref, start_time, end_time,
                            price_vnd_kwh, valid_from, valid_to
                        ) VALUES (%s, %s, %s, 'ADMIN_CONFIGURED', %s, %s, %s, %s, DATE '2099-12-31')
                        """,
                        (cluster_id, tariff.day_type, tariff.band, tariff.start_time, tariff.end_time,
                         tariff.price_vnd_kwh, valid_from),
                    )
                audit.record(
                    cursor, admin, "TARIFFS_REPLACED", "grid_cluster", cluster_id,
                    old={"tariffs": previous},
                    new={"valid_from": valid_from, "tariffs": [item.model_dump() for item in body.tariffs]},
                )
                job_id = enqueue_optimization(cursor, cluster_id, "TARIFF_CHANGED")
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không thay được biểu giá của cụm.") from exc
    finally:
        connection.close()
    return {
        "cluster_id": cluster_id,
        "count": len(body.tariffs),
        "valid_from": valid_from.isoformat(),
        "closed_rows": closed,
        "replaced_rows": replaced,
        **queued_fields(job_id),
    }


@router.post("/forecast")
def run_forecast(
    body: AdminForecastRun,
    _admin: AuthUser = Depends(require_roles("ADMIN")),
):
    """Dự báo từ lượt check-in thực tế (điền 0 giờ trống) và lưu vào demand_forecast."""
    try:
        return forecast_pipeline.run_forecast(
            body.cluster_id, horizon_hours=body.horizon_hours, model=body.model,
            include_simulated=body.include_simulated,
        )
    except forecast_pipeline.NoHistoryError as exc:
        raise api_error(409, "FORECAST_NO_HISTORY", str(exc)) from exc
    except AIUpstreamError as exc:
        raise _forecast_ai_error(exc) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không chạy hoặc không lưu được kết quả dự báo.") from exc


@router.post("/forecast/train")
def train_forecast(
    body: AdminForecastTrain,
    _admin: AuthUser = Depends(require_roles("ADMIN")),
):
    """Huấn luyện lại Hourly Mean + RF/XGBoost, lưu MAE/RMSE vào forecast_model."""
    try:
        return forecast_pipeline.run_training(
            body.cluster_id, models=body.models, include_simulated=body.include_simulated,
        )
    except forecast_pipeline.NoHistoryError as exc:
        raise api_error(409, "FORECAST_NO_HISTORY", str(exc)) from exc
    except AIUpstreamError as exc:
        raise _forecast_ai_error(exc) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không huấn luyện hoặc không lưu được mô hình dự báo.") from exc


def _forecast_ai_error(exc: AIUpstreamError) -> HTTPException:
    """Lỗi AI Engine khi dự báo/huấn luyện theo hợp đồng lỗi chung (503 tạm thời, 502 phản hồi hỏng)."""
    if exc.status_code == 503:
        return api_error(503, "AI_UNAVAILABLE", "AI Engine dự báo tạm thời không phản hồi. Vui lòng thử lại sau.",
                         {"reason": exc.detail})
    return api_error(502, "AI_BAD_RESPONSE", "AI Engine trả kết quả dự báo không hợp lệ.",
                     {"reason": exc.detail, "upstream_status": exc.status_code})


@router.get("/forecast")
def get_forecast(
    cluster_id: int | None = None,
    limit: int = 168,
    _admin: AuthUser = Depends(require_roles("ADMIN")),
):
    if not 1 <= limit <= 1000:
        raise api_error(422, "INVALID_LIMIT", "limit phải nằm trong khoảng 1 đến 1000.")
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu quản trị. Vui lòng thử lại sau.") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT * FROM (
                    SELECT DISTINCT ON (df.cluster_id, df.hour_start)
                           df.forecast_id, df.cluster_id, df.generated_at, df.hour_start,
                           df.pred_arrivals, fm.model_id, fm.name AS model_name,
                           fm.version AS model_version, fm.algorithm, fm.metrics_json,
                           COALESCE(fm.metrics_json->>'data_label', 'REAL') AS data_label,
                           'FORECAST' AS value_kind
                    FROM demand_forecast df
                    LEFT JOIN forecast_model fm ON fm.model_id = df.model_id
                    WHERE (%s IS NULL OR df.cluster_id = %s)
                    ORDER BY df.cluster_id, df.hour_start, df.generated_at DESC, df.forecast_id DESC
                ) latest
                ORDER BY hour_start DESC, forecast_id DESC
                LIMIT %s
                """,
                (cluster_id, cluster_id, limit),
            )
            rows = cursor.fetchall()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tải được dữ liệu dự báo.") from exc
    finally:
        connection.close()
    return {"count": len(rows), "forecasts": rows}
