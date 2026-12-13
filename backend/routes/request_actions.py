"""Owner-checked lifecycle actions for charging requests."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException

from backend import commitment, walkin
from backend.errors import api_error
from backend.jobs import enqueue_optimization, queued_fields
from backend.auth import AuthUser, require_roles
from backend.db import connect, dict_cursor


router = APIRouter(prefix="/api/v1/requests", tags=["Request Lifecycle"])


def _row_value(row, key: str, index: int):
    return row[key] if isinstance(row, Mapping) else row[index]


def _not_found():
    raise api_error(404, "REQUEST_NOT_FOUND", "Không tìm thấy yêu cầu sạc.")


@router.post("/{request_id}/confirm")
def confirm_request(
    request_id: int,
    user: AuthUser = Depends(require_roles("USER")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu yêu cầu sạc. Vui lòng thử lại sau.") from exc
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                cursor.execute(
                    "SELECT status FROM charging_request WHERE request_id = %s AND user_id = %s FOR UPDATE",
                    (request_id, user.user_id),
                )
                row = cursor.fetchone()
                if row is None:
                    _not_found()
                status = _row_value(row, "status", 0)
                if status not in {"SCHEDULED", "CONFIRMED"}:
                    raise api_error(409, "INVALID_REQUEST_STATUS", f"Không thể xác nhận yêu cầu ở trạng thái {status}.",
                                    {"status": status})
                # Cam kết kWh (EV-N06): số kWh lịch hiện tại cấp được cho cả phiên, tới giờ rời.
                # Xác nhận lại không đổi cam kết đang có.
                promised = commitment.confirm(cursor, request_id, user.user_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không xác nhận được yêu cầu sạc.") from exc
    finally:
        connection.close()
    return {"request_id": request_id, "status": "CONFIRMED", **promised}


@router.post("/{request_id}/cancel")
def cancel_request(
    request_id: int,
    user: AuthUser = Depends(require_roles("USER")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu yêu cầu sạc. Vui lòng thử lại sau.") from exc
    cluster_id = None
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                cursor.execute(
                    "SELECT cluster_id, status, station_id, CURRENT_TIMESTAMP AS now FROM charging_request "
                    "WHERE request_id = %s AND user_id = %s FOR UPDATE",
                    (request_id, user.user_id),
                )
                row = cursor.fetchone()
                if row is None:
                    _not_found()
                cluster_id = int(_row_value(row, "cluster_id", 0))
                status = _row_value(row, "status", 1)
                if status not in {"PENDING", "SCHEDULED", "CONFIRMED"}:
                    raise api_error(409, "INVALID_REQUEST_STATUS", f"Không thể hủy yêu cầu ở trạng thái {status}.",
                                    {"status": status})
                cursor.execute(
                    "UPDATE charging_request SET status = 'CANCELLED' WHERE request_id = %s AND user_id = %s",
                    (request_id, user.user_id),
                )
                cursor.execute(
                    "UPDATE schedule SET is_active = FALSE WHERE request_id = %s AND is_active = TRUE "
                    "AND slot_start + INTERVAL '15 minutes' > CURRENT_TIMESTAMP",
                    (request_id,),
                )
                # Cùng transaction với việc hủy: cụm vào hàng đợi, worker xếp lại phần còn lại.
                job_id = enqueue_optimization(cursor, cluster_id, "USER_CANCEL", request_ids=[request_id])
                # Cổng có thể vừa rảnh (kể cả cổng walk-in này đang giữ): người chờ kế tiếp được giữ cổng.
                walkin.promote(cursor, int(_row_value(row, "station_id", 2)), at=_row_value(row, "now", 3))
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không hủy được yêu cầu sạc.") from exc
    finally:
        connection.close()

    return {"request_id": request_id, "status": "CANCELLED", **queued_fields(job_id)}


@router.post("/{request_id}/checkin")
def checkin_request(
    request_id: int,
    user: AuthUser = Depends(require_roles("USER")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu yêu cầu sạc. Vui lòng thử lại sau.") from exc
    session_id = None
    cluster_id = None
    is_late = False
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                cursor.execute(
                    """
                    SELECT cluster_id, status, arrival_time, departure_time, soc_now,
                           CURRENT_TIMESTAMP AS checked_at
                    FROM charging_request
                    WHERE request_id = %s AND user_id = %s
                    FOR UPDATE
                    """,
                    (request_id, user.user_id),
                )
                row = cursor.fetchone()
                if row is None:
                    _not_found()
                cluster_id = int(_row_value(row, "cluster_id", 0))
                status = _row_value(row, "status", 1)
                arrival_time = _row_value(row, "arrival_time", 2)
                departure_time = _row_value(row, "departure_time", 3)
                soc_now = _row_value(row, "soc_now", 4)
                checked_at = _row_value(row, "checked_at", 5)
                if status not in {"SCHEDULED", "CONFIRMED"}:
                    raise api_error(409, "INVALID_REQUEST_STATUS", f"Không thể check-in yêu cầu ở trạng thái {status}.",
                                    {"status": status})
                if checked_at < arrival_time:
                    raise api_error(409, "CHECKIN_TOO_EARLY", "Chỉ được check-in từ giờ đến đã đặt.")
                if checked_at >= departure_time:
                    raise api_error(409, "DEPARTURE_PASSED", "Đã quá giờ rời của yêu cầu.")

                cursor.execute(
                    "SELECT session_id FROM charging_session WHERE request_id = %s AND status = 'IN_PROGRESS' AND end_time IS NULL FOR UPDATE",
                    (request_id,),
                )
                if cursor.fetchone() is not None:
                    raise api_error(409, "SESSION_ALREADY_ACTIVE", "Yêu cầu đã có phiên sạc đang chạy.")
                cursor.execute(
                    """
                    SELECT port_id FROM schedule
                    WHERE request_id = %s AND is_active = TRUE
                      AND slot_start + INTERVAL '15 minutes' > CURRENT_TIMESTAMP
                    ORDER BY slot_start LIMIT 1
                    FOR UPDATE
                    """,
                    (request_id,),
                )
                schedule = cursor.fetchone()
                if schedule is None:
                    raise api_error(409, "NO_ACTIVE_SLOT", "Chưa có slot sạc nào được xếp cho thời điểm check-in.")
                port_id = int(_row_value(schedule, "port_id", 0))
                cursor.execute(
                    """
                    INSERT INTO charging_session (request_id, port_id, start_time, soc_start, status, is_simulated)
                    VALUES (%s, %s, CURRENT_TIMESTAMP, %s, 'IN_PROGRESS', FALSE)
                    RETURNING session_id
                    """,
                    (request_id, port_id, soc_now),
                )
                session = cursor.fetchone()
                session_id = int(_row_value(session, "session_id", 0))
                # Walk-in đang chờ/giữ cổng đã ngồi vào cổng: rời hàng chờ ảo (ticket 19).
                cursor.execute(
                    """
                    UPDATE charging_request
                    SET status = 'CHARGING',
                        walkin_status = CASE WHEN is_walk_in THEN 'SEATED' END,
                        held_port_id = NULL, hold_expires_at = NULL
                    WHERE request_id = %s AND user_id = %s
                    """,
                    (request_id, user.user_id),
                )
                is_late = checked_at > arrival_time
                if is_late:
                    job_id = enqueue_optimization(cursor, cluster_id, "LATE_CHECKIN", request_ids=[request_id])
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không check-in được yêu cầu sạc.") from exc
    finally:
        connection.close()

    response = {"request_id": request_id, "session_id": session_id, "port_id": port_id, "status": "CHARGING"}
    if is_late:
        response.update(queued_fields(job_id))
    return response
