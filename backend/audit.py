"""Nhật ký thao tác ADMIN/HOST (bảng ``audit_log``, ticket 17, D-09).

Route gọi ``record(cursor, actor, ...)`` **trong** transaction của chính nó, ngay sau khi
thay đổi dữ liệu: thay đổi và dòng nhật ký cùng commit hoặc cùng rollback, nên không có
nhật ký cho thao tác thất bại và không có thao tác thành công mà thiếu nhật ký.

``old``/``new`` là dict các cột bị chạm (giá trị trước/sau); ``None`` khi tạo mới / xóa.
Decimal, date/time/datetime được đổi sang JSON (số thực, ISO 8601).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from backend.auth import AuthUser


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    raise TypeError(f"Không ghi được {type(value).__name__} vào audit_log")


def _dump(value: Mapping[str, Any] | None) -> str | None:
    if value is None:
        return None
    return json.dumps(dict(value), default=_json_default, ensure_ascii=False, sort_keys=True)


def record(
    cursor: Any,
    actor: AuthUser,
    action: str,
    entity_type: str,
    entity_id: int | None,
    *,
    old: Mapping[str, Any] | None = None,
    new: Mapping[str, Any] | None = None,
) -> None:
    """Ghi một dòng nhật ký trong transaction hiện tại của ``cursor``."""
    cursor.execute(
        """
        INSERT INTO audit_log (
            actor_user_id, actor_role, actor_email, action, entity_type, entity_id,
            old_value, new_value
        ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
        """,
        (
            int(actor.user_id), actor.role, actor.email, action, entity_type,
            int(entity_id) if entity_id is not None else None, _dump(old), _dump(new),
        ),
    )


def changed(old: Mapping[str, Any], new: Mapping[str, Any]) -> tuple[dict, dict]:
    """Chỉ giữ các khóa có giá trị khác nhau giữa ``old`` và ``new`` (so sau khi đổi JSON)."""
    def normalized(value: Any) -> str:
        if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
            value = float(value)
        return json.dumps(value, default=_json_default)

    keys = sorted(set(old) | set(new))
    differing = [key for key in keys if normalized(old.get(key)) != normalized(new.get(key))]
    return {key: old.get(key) for key in differing}, {key: new.get(key) for key in differing}
