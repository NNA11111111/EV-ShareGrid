"""Cam kết năng lượng sau khi người dùng xác nhận lịch (EV-N06, ticket 16).

Khi xác nhận, người dùng được hứa ``committed_kwh`` = số kWh lưới mà lịch hiện hành cấp được
cho cả phiên (``energy_needed_kwh − shortfall_kwh``, gồm phần đã nạp), có hiệu lực tới
``commit_until = departure_time``. Lịch hiện hành đã do solver xếp dưới trần trạm/cụm, nên
chỉ hứa phần dư địa thực sự còn. Xác nhận lại không đổi cam kết đang có.

Chỉ cam kết số kWh: solver vẫn được dời giờ và cổng, không bao giờ nới trần. Cam kết hết
hiệu lực khi tới giờ rời, NO_SHOW, hoặc người dùng sửa giờ/SOC (trigger
``trg_clear_commitment_on_edit``). AI nhận cam kết trong snapshot và trả ``commitment_met``;
khi lượt tối ưu làm cam kết bị phá, ``ai_contract.save_schedule_version`` ghi notification
khẩn ``COMMITMENT_BROKEN`` (một lần, thay cho thông báo đổi lịch thường).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from backend.clock import VN_TZ


COMMITMENT_STATUSES = ("CONFIRMED", "CHARGING")


def confirm(cursor: Any, request_id: int, user_id: int) -> dict[str, Any]:
    """Chuyển request sang CONFIRMED và chốt cam kết từ lịch hiện hành (trong transaction gọi)."""
    cursor.execute(
        """
        UPDATE charging_request
        SET committed_kwh = CASE WHEN status = 'CONFIRMED' AND committed_kwh IS NOT NULL
                                 THEN committed_kwh
                                 ELSE GREATEST(0, energy_needed_kwh - COALESCE(shortfall_kwh, 0)) END,
            commit_until = CASE WHEN status = 'CONFIRMED' AND commit_until IS NOT NULL
                                THEN commit_until ELSE departure_time END,
            status = 'CONFIRMED'
        WHERE request_id = %s AND user_id = %s
        RETURNING committed_kwh, commit_until
        """,
        (request_id, user_id),
    )
    row = cursor.fetchone()
    if row is None:
        return fields(None, None)
    return fields(_value(row, "committed_kwh", 0), _value(row, "commit_until", 1))


def fields(committed_kwh: Any, commit_until: datetime | None) -> dict[str, Any]:
    """Hai trường cam kết trong phản hồi API: số kWh (float) và thời điểm ISO +07:00, hoặc None."""
    return {
        "committed_kwh": None if committed_kwh is None else float(committed_kwh),
        "commit_until": None if commit_until is None else commit_until.astimezone(VN_TZ).isoformat(),
    }


def _value(row: Any, key: str, index: int) -> Any:
    return row[key] if isinstance(row, Mapping) else row[index]
