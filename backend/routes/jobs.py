"""Trạng thái job tối ưu lại cụm cho chủ request (ticket 10): ``GET /api/v1/jobs/{job_id}``."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from backend.auth import AuthUser, require_roles
from backend.db import connect
from backend.errors import api_error
from backend.jobs import job_status_for_user


router = APIRouter(prefix="/api/v1/jobs", tags=["Optimization Jobs"])


@router.get("/{job_id}")
def get_job(job_id: int, user: AuthUser = Depends(require_roles("USER"))):
    """Trạng thái job (đi theo job thay thế nếu job đã bị thay); chỉ chủ một request trong job xem được.

    Client polling tới khi ``status`` là COMPLETED, hoặc FAILED mà ``retry_at`` là null.
    """
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không kết nối được cơ sở dữ liệu") from exc
    try:
        with connection.cursor() as cursor:
            status = job_status_for_user(cursor, job_id, user.user_id)
        connection.rollback()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không đọc được trạng thái job") from exc
    finally:
        connection.close()
    if status is None:
        raise api_error(404, "JOB_NOT_FOUND", "Không tìm thấy job tối ưu của bạn", job_id=job_id)
    return status
