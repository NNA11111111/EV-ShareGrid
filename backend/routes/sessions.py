"""Vòng đời phiên sạc của USER (ticket 11): /stop, /complete, /late, /progress.

Route chỉ mở transaction, gọi ``backend.sessions`` và dựng phản hồi; bảng chuyển trạng thái
và tác dụng phụ nằm ở module đó. Hợp đồng JSON: scratchpad notes/session-api.md.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from backend import sessions
from backend.auth import AuthUser, require_roles
from backend.db import dict_cursor, transaction
from backend.errors import api_error
from backend.jobs import queued_fields


router = APIRouter(prefix="/api/v1/requests", tags=["Charging Session"])


def _unavailable() -> HTTPException:
    return api_error(503, "DATABASE_UNAVAILABLE", "Cơ sở dữ liệu tạm thời không phản hồi.")


def _number(value: Any) -> float | None:
    return None if value is None else float(Decimal(value))


def _job_fields(job_id: int | None) -> dict[str, Any]:
    if job_id is None:
        return {"optimization_status": None, "job_id": None, "reoptimize": None}
    return queued_fields(job_id)


def _session_response(result: sessions.TransitionResult) -> dict[str, Any]:
    session = result.session or {}
    return {
        "request_id": result.request_id,
        "status": result.status,
        "previous_status": result.from_status,
        "session_id": session.get("session_id"),
        "port_id": session.get("port_id"),
        "start_time": sessions.iso(session.get("start_time")),
        "end_time": sessions.iso(session.get("end_time")),
        "energy_kwh": _number(session.get("energy_kwh", 0)),
        "soc_end": _number(session.get("soc_end")),
        "cost_energy_vnd": _number(session.get("cost_energy_vnd", 0)),
        "stop_reason": session.get("stop_reason", sessions.STOP_REASONS[result.event]),
        "is_simulated": True,
        "freed_slots": result.freed_slots,
        **_job_fields(result.job_id),
    }


def _run(action):
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            return action(cursor)
    except sessions.LifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - lỗi DB không lộ chi tiết
        raise _unavailable() from exc


def _close(request_id: int, user: AuthUser, event: str) -> dict[str, Any]:
    result = _run(lambda cursor: sessions.transition(cursor, request_id, event, user_id=user.user_id))
    return _session_response(result)


@router.post("/{request_id}/stop")
def stop_charging(request_id: int, user: AuthUser = Depends(require_roles("USER"))):
    """Rời sớm / dừng sạc: CHARGING → DONE, ``stop_reason = USER_STOPPED``."""
    return _close(request_id, user, "STOP")


@router.post("/{request_id}/complete")
def complete_charging(request_id: int, user: AuthUser = Depends(require_roles("USER"))):
    """Kết thúc phiên bình thường (rút sạc): CHARGING → DONE, ``stop_reason = COMPLETED``."""
    return _close(request_id, user, "COMPLETE")


class LateArrival(BaseModel):
    """Đúng một trong hai: số phút trễ so với giờ đến đã đặt, hoặc giờ đến mới (ISO có múi giờ)."""

    delay_minutes: int | None = Field(default=None, ge=1, le=24 * 60)
    new_arrival_time: AwareDatetime | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "LateArrival":
        if (self.delay_minutes is None) == (self.new_arrival_time is None):
            raise ValueError("Gửi đúng một trong delay_minutes hoặc new_arrival_time")
        return self

    def arrival_after(self, arrival: datetime) -> datetime:
        if self.new_arrival_time is not None:
            return self.new_arrival_time
        return arrival + timedelta(minutes=self.delay_minutes)


@router.post("/{request_id}/late")
def report_late_arrival(
    request_id: int,
    body: LateArrival,
    user: AuthUser = Depends(require_roles("USER")),
):
    """Báo đến trễ trước khi check-in: dời giờ đến, nhả slot trước giờ đến mới, xếp job."""

    def action(cursor):
        cursor.execute(
            "SELECT arrival_time FROM charging_request WHERE request_id = %s AND user_id = %s FOR UPDATE",
            (request_id, user.user_id),
        )
        row = cursor.fetchone()
        if row is None:
            raise sessions.RequestNotFound(request_id)
        return sessions.transition(
            cursor, request_id, "REPORT_LATE", user_id=user.user_id,
            new_arrival=body.arrival_after(row["arrival_time"]),
        )

    result = _run(action)
    return {
        "request_id": result.request_id,
        "status": result.status,
        "previous_arrival_time": sessions.iso(result.extra["previous_arrival_time"]),
        "arrival_time": sessions.iso(result.extra["arrival_time"]),
        "departure_time": sessions.iso(result.extra["departure_time"]),
        "freed_slots": result.freed_slots,
        **_job_fields(result.job_id),
    }


@router.get("/{request_id}/progress")
def charging_progress(request_id: int, user: AuthUser = Depends(require_roles("USER"))):
    """% pin, kWh đã nạp, thời gian còn lại — ước tính theo lịch, ``is_simulated = true``."""
    return _run(lambda cursor: sessions.progress(cursor, request_id, user_id=user.user_id))
