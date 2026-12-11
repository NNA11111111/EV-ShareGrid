"""Tác dụng phụ khi trạm rời khỏi / quay lại snapshot của cụm (dùng chung ADMIN và HOST).

Snapshot AI chỉ gồm trạm ``status = 'ACTIVE'``. Trạm bị hủy duyệt, từ chối, khóa hay HOST
đưa cả trạm về MAINTENANCE/OFFLINE thì request đặt ở đó không xếp lại được: phải đánh dấu
FAILED kèm thông báo (không bỏ request âm thầm). Mọi hàm chạy trong transaction của route.
"""

from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from backend import audit
from backend.ai_contract import build_cluster_snapshot
from backend.auth import AuthUser
from backend.clock import vn_iso
from backend.errors import api_error
from backend.jobs import enqueue_optimization


WITHDRAWN_REQUEST_STATUSES = ("PENDING", "SCHEDULED", "CONFIRMED")
# Trạng thái HOST tự chuyển qua lại được (trạm đã được ADMIN duyệt).
OPERATING_STATUSES = ("ACTIVE", "MAINTENANCE", "OFFLINE")
# Trần một trạm (kW): lớn hơn trạm lớn nhất trong dữ liệu Đà Nẵng (350 kW) và bằng trần cụm lớn nhất.
MAX_STATION_POWER_KW = 1_000
EDITABLE_COLUMNS = (
    "name", "address", "province", "area_label", "supported_vehicle_type", "lat", "lng",
    "open_time", "close_time", "is_24h", "station_power_kw", "service_fee_vnd", "max_session_minutes",
)
# Đổi các cột này ở trạm ACTIVE làm thay đổi bài toán lập lịch → dựng thử snapshot + xếp job.
SCHEDULING_COLUMNS = frozenset({
    "station_power_kw", "open_time", "close_time", "is_24h", "supported_vehicle_type", "max_session_minutes",
})
STATION_COLUMNS = ("station_id", "cluster_id", "owner_id", "status", "verified", "expected_back_at") + EDITABLE_COLUMNS


class StationEdit(BaseModel):
    """Sửa một phần thông tin trạm (HOST chủ trạm hoặc ADMIN); chỉ trường có trong body được đổi."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    address: str | None = Field(default=None, min_length=1)
    province: str | None = Field(default=None, min_length=1, max_length=50)
    area_label: str | None = Field(default=None, max_length=50)
    supported_vehicle_type: Literal["ALL", "CAR", "MOTORBIKE"] | None = None
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    open_time: time | None = None
    close_time: time | None = None
    is_24h: bool | None = None
    station_power_kw: float | None = Field(default=None, gt=0, le=MAX_STATION_POWER_KW)
    service_fee_vnd: float | None = Field(default=None, ge=0, le=10_000_000)
    max_session_minutes: int | None = Field(default=None, ge=15, le=1440)

    @field_validator("name", "address", "province")
    @classmethod
    def _nonblank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value

    @model_validator(mode="after")
    def _consistent(self):
        given = self.model_fields_set
        if not given:
            raise ValueError("gửi ít nhất một trường cần sửa")
        for name in given - {"area_label"}:
            if getattr(self, name) is None:
                raise ValueError(f"{name} không được null")
        if ("lat" in given) != ("lng" in given):
            raise ValueError("lat and lng must be supplied together")
        return self


def station_json(row: Any) -> dict:
    result = {column: row[column] for column in STATION_COLUMNS}
    for column, value in result.items():
        if isinstance(value, Decimal):
            result[column] = float(value)
        elif isinstance(value, time):
            result[column] = value.strftime("%H:%M")
        elif isinstance(value, datetime):
            result[column] = vn_iso(value)
    for column in ("station_id", "cluster_id", "owner_id"):
        if result[column] is not None:
            result[column] = int(result[column])
    return result


def _locked_station(cursor: Any, station_id: int, owner_id: int | None) -> dict:
    cursor.execute(
        f"""
        SELECT {", ".join(STATION_COLUMNS)}, name AS station_name
        FROM charging_station
        WHERE station_id = %s AND (%s::bigint IS NULL OR owner_id = %s)
        FOR UPDATE
        """,
        (station_id, owner_id, owner_id),
    )
    row = cursor.fetchone()
    if row is None:
        raise api_error(404, "STATION_NOT_FOUND", "Không tìm thấy trạm sạc.", {"station_id": station_id})
    return row


def edit_station(
    cursor: Any, actor: AuthUser, station_id: int, body: StationEdit, *, owner_id: int | None = None,
) -> tuple[dict, int | None]:
    """Sửa trạm trong transaction của route, ghi audit ``STATION_UPDATED`` (chỉ cột đổi).

    ``owner_id`` (HOST) giới hạn trạm của chủ đó. HOST sửa trạm REJECTED → PENDING (gửi duyệt
    lại); HOST không sửa được trạm LOCKED, và chỉ được hạ (không tăng) ``station_power_kw`` của
    trạm đã duyệt — tăng trần cần ADMIN duyệt lại (CLAUDE.md §4.3.2). Trạm ACTIVE đổi cột lập
    lịch → dựng thử snapshot (409 nếu hỏng) và xếp job ``STATION_UPDATED``.
    Trả (trạm sau khi sửa, job_id | None).
    """
    row = _locked_station(cursor, station_id, owner_id)
    before = station_json(row)
    if before["status"] == "LOCKED" and actor.role != "ADMIN":
        raise api_error(409, "STATION_LOCKED", "Trạm đang bị quản trị viên khóa, không sửa được.",
                        {"station_id": station_id})
    changes = body.model_dump(exclude_unset=True)
    requested_kw = changes.get("station_power_kw")
    if (actor.role != "ADMIN" and before["status"] in OPERATING_STATUSES and requested_kw is not None
            and requested_kw > before["station_power_kw"]):
        raise api_error(
            409, "STATION_POWER_INCREASE_NEEDS_ADMIN", "Tăng công suất trạm cần quản trị viên duyệt lại",
            {"station_id": station_id, "station_power_kw": before["station_power_kw"], "requested_kw": requested_kw},
            ["Giữ hoặc hạ công suất trạm, hoặc liên hệ quản trị viên để duyệt mức công suất mới"],
        )
    is_24h = changes.get("is_24h", row["is_24h"])
    opens = changes.get("open_time", row["open_time"])
    closes = changes.get("close_time", row["close_time"])
    if not is_24h and opens == closes:
        raise api_error(422, "STATION_HOURS_INVALID", "Trạm không mở 24h thì giờ mở và giờ đóng phải khác nhau.",
                        {"open_time": str(opens)[:5], "close_time": str(closes)[:5]})
    if before["status"] == "REJECTED" and actor.role == "HOST":
        changes["status"] = "PENDING"
    assignments = [f"{column} = %({column})s" for column in changes]
    if "lat" in changes:
        assignments.append("location = ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326)")
    cursor.execute(
        f"UPDATE charging_station SET {', '.join(assignments)} WHERE station_id = %(station_id)s "
        f"RETURNING {', '.join(STATION_COLUMNS)}",
        {**changes, "station_id": station_id},
    )
    after = station_json(cursor.fetchone())
    old, new = audit.changed(before, after)
    audit.record(cursor, actor, "STATION_UPDATED", "charging_station", station_id, old=old, new=new)
    job_id = None
    if after["status"] == "ACTIVE" and SCHEDULING_COLUMNS & set(new):
        dry_run_cluster_snapshot(cursor, after["cluster_id"], station_id, "sửa trạm")
        job_id = enqueue_optimization(cursor, after["cluster_id"], "STATION_UPDATED")
    return after, job_id


STATUS_CAUSES = {
    "MAINTENANCE": "được chủ trạm chuyển sang bảo trì",
    "OFFLINE": "được chủ trạm báo ngừng hoạt động",
}


def set_station_status(
    cursor: Any, actor: AuthUser, station_id: int, status: str, expected_back_at: datetime | None,
    *, owner_id: int | None = None,
) -> tuple[dict, list[int], int | None]:
    """Đặt cả trạm ACTIVE/MAINTENANCE/OFFLINE (trạm đã được duyệt), ghi audit
    ``STATION_STATUS_CHANGED``. Rời ACTIVE → request đã đặt FAILED kèm thông báo, job
    ``STATION_FAULT``; quay lại ACTIVE → dựng thử snapshot, job ``STATION_RESTORED``."""
    row = _locked_station(cursor, station_id, owner_id)
    before = station_json(row)
    if before["status"] not in OPERATING_STATUSES:
        code, message = (
            ("STATION_LOCKED", "Trạm đang bị quản trị viên khóa.") if before["status"] == "LOCKED"
            else ("STATION_NOT_APPROVED", "Trạm chưa được duyệt nên chưa đổi trạng thái vận hành được.")
        )
        raise api_error(409, code, message, {"station_id": station_id, "status": before["status"]})
    cursor.execute(
        f"""
        UPDATE charging_station SET status = %s, expected_back_at = %s
        WHERE station_id = %s RETURNING {", ".join(STATION_COLUMNS)}
        """,
        (status, expected_back_at, station_id),
    )
    after = station_json(cursor.fetchone())
    affected: list[int] = []
    if status != "ACTIVE":
        affected = fail_requests_at_station(cursor, station_id, row["station_name"], STATUS_CAUSES[status])
    audit.record(
        cursor, actor, "STATION_STATUS_CHANGED", "charging_station", station_id,
        old={"status": before["status"], "expected_back_at": before["expected_back_at"]},
        new={"status": after["status"], "expected_back_at": after["expected_back_at"],
             "affected_request_ids": affected},
    )
    job_id = None
    if status == "ACTIVE" and before["status"] != "ACTIVE":
        dry_run_cluster_snapshot(cursor, after["cluster_id"], station_id, "mở lại trạm")
        job_id = enqueue_optimization(cursor, after["cluster_id"], "STATION_RESTORED")
    elif status != "ACTIVE" and before["status"] == "ACTIVE":
        job_id = enqueue_optimization(cursor, after["cluster_id"], "STATION_FAULT")
    return after, affected, job_id


def fail_requests_at_station(cursor: Any, station_id: int, station_name: str | None, cause: str) -> list[int]:
    """Request PENDING/SCHEDULED/CONFIRMED của trạm → FAILED, ngừng slot chưa chạy xong,
    mỗi chủ request một thông báo ``STATION_UNAVAILABLE`` nêu ``cause`` (ví dụ
    "bị quản trị viên hủy duyệt"). Request CHARGING không đổi ở đây (ticket 11)."""
    cursor.execute(
        """
        UPDATE charging_request SET status = 'FAILED'
        WHERE station_id = %s AND status = ANY(%s)
        RETURNING request_id, user_id
        """,
        (station_id, list(WITHDRAWN_REQUEST_STATUSES)),
    )
    rows = sorted(cursor.fetchall(), key=lambda row: row["request_id"])
    if not rows:
        return []
    request_ids = [int(row["request_id"]) for row in rows]
    cursor.execute(
        """
        UPDATE schedule SET is_active = FALSE
        WHERE request_id = ANY(%s) AND is_active
          AND slot_start + INTERVAL '15 minutes' > CURRENT_TIMESTAMP
        """,
        (request_ids,),
    )
    name = station_name or f"#{station_id}"
    for row in rows:
        cursor.execute(
            """
            INSERT INTO notification (user_id, request_id, type, title, body)
            VALUES (%s, %s, 'STATION_UNAVAILABLE', %s, %s)
            """,
            (
                row["user_id"],
                row["request_id"],
                "Trạm sạc tạm ngừng – lịch đã bị hủy",
                f"Trạm {name} vừa {cause} nên tạm ngừng nhận xe. "
                f"Yêu cầu sạc #{row['request_id']} không còn được xếp lịch; "
                "vui lòng đặt lại ở trạm khác.",
            ),
        )
    return request_ids


def notify_station_owner(cursor: Any, owner_id: int | None, kind: str, title: str, body: str) -> None:
    """Thông báo cho HOST chủ trạm (không gắn request). Trạm không có chủ (seed/OSM) thì bỏ qua."""
    if owner_id is None:
        return
    cursor.execute(
        "INSERT INTO notification (user_id, request_id, type, title, body) VALUES (%s, NULL, %s, %s, %s)",
        (owner_id, kind, title, body),
    )


def dry_run_cluster_snapshot(cursor: Any, cluster_id: int, station_id: int, action: str) -> None:
    """Dựng thử snapshot AI của cụm (đã thấy trạm vừa ACTIVE) trong cùng transaction.

    Lỗi → 409 ``STATION_SNAPSHOT_INVALID`` và transaction rollback, nên trạm giữ trạng thái cũ
    và các thao tác khác trong cụm không bị một trạm cấu hình hỏng làm sập. ``action`` là cụm
    từ đầu câu lỗi, ví dụ "duyệt trạm".
    """
    try:
        build_cluster_snapshot(cursor, cluster_id, 0)
    except ValueError as exc:
        raise api_error(
            409, "STATION_SNAPSHOT_INVALID",
            f"Không thể {action}: dữ liệu cụm sau khi thêm trạm không lập lịch được. Chi tiết: {exc}",
            {"station_id": station_id, "cluster_id": cluster_id, "reason": str(exc)},
            [
                "Kiểm tra biểu giá của cụm phủ kín 24 giờ tới",
                "Kiểm tra giờ mở cửa, đầu nối và công suất cổng của trạm",
            ],
        ) from exc
