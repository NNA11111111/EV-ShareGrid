"""Tiền VND: tính bằng ``Decimal`` (CLAUDE.md §7, cột NUMERIC), làm tròn 0,01 đồng khi chốt.

JSON trả ra vẫn là số thực (``to_json``) như trước để FE không đổi.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any


CENT = Decimal("0.01")


def dec(value: Any) -> Decimal:
    """Decimal từ NUMERIC/int/str/float (float đi qua ``str`` để không mang sai số nhị phân)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    return Decimal(value)


def money(value: Any) -> Decimal:
    """Làm tròn tới 0,01 đồng (nửa lên)."""
    return dec(value).quantize(CENT, rounding=ROUND_HALF_UP)


def to_json(value: Decimal | None) -> float | None:
    return None if value is None else float(value)
