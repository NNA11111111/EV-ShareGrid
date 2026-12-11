"""Hợp đồng lỗi API dùng chung cho mọi route.

``{"detail": {"code": "<UPPER_SNAKE>", "message": "<tiếng Việt>", "details": {...}, "suggestions": [...]}}``;
FE hiển thị ``detail.message`` và rẽ nhánh theo ``detail.code``.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException


_CODE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def api_error(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    suggestions: list[Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
    **detail_fields: Any,
) -> HTTPException:
    """Tạo HTTPException theo hợp đồng lỗi; ``raise api_error(...)`` ở route.

    ``details`` có thể truyền dạng dict hoặc từ khóa (``api_error(404, ..., station_id=7)``).
    """
    if not _CODE.match(code):
        raise ValueError(f"Mã lỗi phải dạng UPPER_SNAKE: {code!r}")
    return HTTPException(
        status_code=status_code,
        detail={
            "code": code,
            "message": message,
            "details": {**(details or {}), **detail_fields},
            "suggestions": suggestions or [],
        },
        headers=headers,
    )


def database_unavailable(message: str = "Cơ sở dữ liệu tạm thời không phản hồi. Vui lòng thử lại sau.",
                         exc: Exception | None = None) -> HTTPException:
    """503 DATABASE_UNAVAILABLE; ghi tên lớp ngoại lệ (không lộ chi tiết) khi có."""
    return api_error(503, "DATABASE_UNAVAILABLE", message, {"error": type(exc).__name__} if exc else None)
