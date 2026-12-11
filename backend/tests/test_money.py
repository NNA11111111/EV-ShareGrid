"""Tiền VND tính bằng Decimal (CLAUDE.md §7: tiền NUMERIC, không float)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from backend.tariff_book import TariffInterval, charge_now_cost


TZ = ZoneInfo("Asia/Ho_Chi_Minh")
START = datetime(2026, 12, 11, 10, 0, tzinfo=TZ)


def test_charge_now_cost_is_exact_to_the_dong_cent():
    intervals = [TariffInterval(START, START + timedelta(hours=2), "NORMAL", Decimal("2400.10"))]

    # 1 kWh ở 3 kW = 20 phút, cùng một khung giá.
    cost = charge_now_cost(intervals, START, 3, 1)

    assert isinstance(cost, Decimal)
    assert cost == Decimal("2400.10")


def test_charge_now_cost_splits_exactly_across_price_bands():
    middle = START + timedelta(minutes=30)
    intervals = [
        TariffInterval(START, middle, "NORMAL", Decimal("2700")),
        TariffInterval(middle, START + timedelta(hours=3), "PEAK", Decimal("4212")),
    ]

    # 7 kWh ở 7 kW: 30 phút giá 2.700 (3,5 kWh) + 30 phút giá 4.212 (3,5 kWh).
    cost = charge_now_cost(intervals, START, 7, 7)

    assert cost == Decimal("24192.00")


def test_no_power_means_no_reference_cost():
    assert charge_now_cost([], START, 0, 5) is None
