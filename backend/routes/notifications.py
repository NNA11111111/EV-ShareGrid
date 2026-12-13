"""User-scoped notification inbox."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from backend import notification_stream
from backend.auth import AuthUser, require_roles
from backend.db import connect, dict_cursor
from backend.errors import api_error


router = APIRouter(prefix="/api/v1/notifications", tags=["Notifications"])
ALL_ROLES = require_roles("USER", "HOST", "ADMIN")


@router.get("")
def list_notifications(
    limit: int = Query(default=50, ge=1, le=200),
    user: AuthUser = Depends(ALL_ROLES),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu thông báo. Vui lòng thử lại sau.") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT notif_id, request_id, type, title, body, channel,
                       created_at, sent_at, read_at, payload_json AS payload
                FROM notification
                WHERE user_id = %s
                ORDER BY created_at DESC, notif_id DESC
                LIMIT %s
                """,
                (user.user_id, limit),
            )
            rows = cursor.fetchall()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tải được thông báo.") from exc
    finally:
        connection.close()
    return {"count": len(rows), "notifications": rows}


@router.get("/stream")
async def stream_notifications(
    request: Request,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    user: AuthUser = Depends(ALL_ROLES),
):
    """SSE: đẩy thông báo mới của người gọi ngay khi được commit (PostgreSQL LISTEN/NOTIFY).

    ``event: notification`` có ``id`` = ``notif_id`` và ``data`` = JSON như một dòng của
    ``GET /notifications``; ``: ping`` mỗi 15 s. Kết nối lại với ``Last-Event-ID`` để nhận phần
    bị lỡ; không có thì chỉ nhận thông báo tạo sau khi mở luồng.
    """
    try:
        after = int(last_event_id) if last_event_id not in (None, "") else None
    except ValueError:
        after = None
    return StreamingResponse(
        notification_stream.event_stream(user.user_id, after, request.is_disconnected),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.patch("/{notification_id}/read")
def mark_notification_read(
    notification_id: int,
    user: AuthUser = Depends(ALL_ROLES),
):
    try:
        connection = connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không truy cập được dữ liệu thông báo. Vui lòng thử lại sau.") from exc
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                cursor.execute(
                    """
                    UPDATE notification
                    SET read_at = COALESCE(read_at, CURRENT_TIMESTAMP)
                    WHERE notif_id = %s AND user_id = %s
                    RETURNING notif_id, read_at
                    """,
                    (notification_id, user.user_id),
                )
                row = cursor.fetchone()
                if row is None:
                    raise api_error(404, "NOTIFICATION_NOT_FOUND", "Không tìm thấy thông báo.")
                result = {"notification_id": int(row["notif_id"]), "read_at": row["read_at"]}
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không đánh dấu được thông báo đã đọc.") from exc
    finally:
        connection.close()
    return result
