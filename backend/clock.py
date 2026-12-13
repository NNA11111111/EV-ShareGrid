"""Giờ Việt Nam và slot 15 phút: một chỗ cho mọi module backend.

- ``VN_TZ``: Asia/Ho_Chi_Minh (CLAUDE.md §7).
- ``SLOT_MINUTES`` / ``SLOT`` / ``SLOT_HOURS``: slot lập lịch 15 phút (Δt = 0,25 h).
- ``vn_iso(instant)``: ISO 8601 có ``+07:00`` (None giữ None) cho JSON trả ra.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo


VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SLOT_MINUTES = 15
SLOT = timedelta(minutes=SLOT_MINUTES)
SLOT_HOURS = Decimal(SLOT_MINUTES) / Decimal(60)


def vn_iso(instant: datetime | None) -> str | None:
    return None if instant is None else instant.astimezone(VN_TZ).isoformat()
