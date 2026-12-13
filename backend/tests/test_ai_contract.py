from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from backend import tariff_book
from backend.ai_contract import (
    build_cluster_snapshot,
    pick_request_result,
    to_ai_connector,
)


TZ = ZoneInfo("Asia/Ho_Chi_Minh")


class TariffCursor:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, query, params):
        assert "FROM tariff_window" in query

    def fetchall(self):
        return self.rows


def tariff_row(day_type, price, start="00:00", end="24:00", valid_from=date(2026, 11, 1)):
    return {
        "day_type": day_type,
        "start_time": start,
        "end_time": end,
        "price_vnd_kwh": Decimal(price),
        "valid_from": valid_from,
        "valid_to": date(2099, 12, 31),
    }


@pytest.mark.parametrize(("day", "expected_price"), [(21, 4212), (22, 2700)])
def test_tariffs_prefer_evn_on_saturday_and_sunday(day, expected_price):
    cursor = TariffCursor([
        tariff_row("MON_SAT", 4212, "17:30", "22:30"),
        tariff_row("SUNDAY", 2700, "06:00"),
        tariff_row("WEEKEND", 2400),
    ])
    start = datetime(2026, 11, day, 17, 30, tzinfo=TZ)
    end = start + timedelta(hours=5)
    intervals = tariff_book.timeline(cursor, 1, start, end)
    assert [(i.start, i.end, i.price_vnd_kwh) for i in intervals] == [(start, end, expected_price)]


@pytest.mark.parametrize(("day", "expected_price"), [(20, 1600), (21, 2400), (22, 2400)])
def test_tariffs_fall_back_to_legacy_day_types(day, expected_price):
    cursor = TariffCursor([tariff_row("WEEKDAY", 1600), tariff_row("WEEKEND", 2400)])
    start = datetime(2026, 11, day, 17, 30, tzinfo=TZ)
    intervals = tariff_book.timeline(cursor, 1, start, start + timedelta(hours=1))
    assert [interval.price_vnd_kwh for interval in intervals] == [expected_price]


class SnapshotCursor:
    def __init__(self):
        self.one = None
        self.many = []
        self.executed = []

    def execute(self, query, params=()):
        normalized = " ".join(query.split())
        self.executed.append((normalized, params))
        self.one = None
        self.many = []
        if "FROM grid_cluster" in normalized:
            self.one = {"cluster_id": 7, "grid_limit_kw": Decimal("12"), "timezone": "Asia/Ho_Chi_Minh"}
        elif "FROM charging_station" in normalized:
            self.many = [{
                "station_id": 10,
                "station_power_kw": Decimal("12"),
                "open_time": time(0),
                "close_time": time(0),
                "is_24h": True,
            }]
        elif "FROM port p" in normalized:
            self.many = [{
                "port_id": 20,
                "station_id": 10,
                "connector_type": "CCS2_DC",
                "control_type": "CONTINUOUS",
                "status": "OCCUPIED",
                "min_power_kw": Decimal("0"),
                "max_power_kw": Decimal("11"),
            }]
        elif "FROM charging_request cr" in normalized:
            self.many = [{
                "request_id": 31,
                "station_id": 10,
                "arrival_time": datetime(2026, 11, 18, 17, 0, tzinfo=TZ),
                "departure_time": datetime(2026, 11, 18, 18, 0, tzinfo=TZ),
                "battery_kwh_snapshot": Decimal("60"),
                "max_kw_snapshot": Decimal("11"),
                "energy_needed_kwh": Decimal("12.345678"),
                "priority_weight": Decimal("1"),
                "status": "CHARGING",
                "connector_type": "CCS2_DC",
                "energy_delivered_kwh": Decimal("2.5"),
                "locked_port_id": 20,
            }]
        elif "FROM schedule sc" in normalized:
            self.many = [
                {
                    "request_id": 31,
                    "port_id": 20,
                    "slot_start": datetime(2026, 11, 18, 16, 45, tzinfo=TZ),
                    "power_kw": Decimal("2"),
                },
                {
                    "request_id": 31,
                    "port_id": 20,
                    "slot_start": datetime(2026, 11, 18, 17, 0, tzinfo=TZ),
                    "power_kw": Decimal("2"),
                },
            ]
        elif "FROM tariff_window" in normalized:
            self.many = [
                {
                    "day_type": "WEEKDAY",
                    "start_time": time(0),
                    "end_time": time(12),
                    "price_vnd_kwh": Decimal("1600"),
                    "valid_from": date(2025, 1, 1),
                    "valid_to": date(2099, 12, 31),
                },
                {
                    "day_type": "WEEKDAY",
                    "start_time": time(12),
                    "end_time": time(0),
                    "price_vnd_kwh": Decimal("2400"),
                    "valid_from": date(2025, 1, 1),
                    "valid_to": date(2099, 12, 31),
                },
            ]
        else:
            raise AssertionError(f"Unexpected SQL: {normalized}")

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.many


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("CCS2_DC", "CCS2"),
        ("CCS2", "CCS2"),
        ("AC_HOME_VINFAST_ADAPTER", "AC_HOME"),
        ("AC_HOME", "AC_HOME"),
        ("Type2", "Type2"),
        ("CHAdeMO", "CHAdeMO"),
    ],
)
def test_to_ai_connector_maps_catalog_values(source, expected):
    assert to_ai_connector(source) == expected


def test_to_ai_connector_rejects_unknown_name_clearly():
    with pytest.raises(ValueError, match="Unsupported connector_type.*CCS2.*Type2"):
        to_ai_connector("TeslaSuperPlug")


def test_build_cluster_snapshot_matches_ai_contract_and_freezes_elapsed_and_running_slots():
    cursor = SnapshotCursor()
    now = datetime(2026, 11, 18, 17, 7, tzinfo=TZ)

    snapshot = build_cluster_snapshot(cursor, 7, 42, snapshot_time=now)

    assert snapshot["cluster_id"] == "7"
    assert snapshot["input_version"] == 42
    assert snapshot["slot_minutes"] == 15
    assert snapshot["requests"][0]["connector_type"] == "CCS2"
    assert snapshot["requests"][0]["energy_needed_kwh"] == 12.345678
    assert snapshot["requests"][0]["energy_delivered_kwh"] == 2.5
    assert snapshot["requests"][0]["locked_port_id"] == "20"
    assert snapshot["stations"][0]["ports"][0]["status"] == "ACTIVE"
    assert [slot["slot_start"] for slot in snapshot["previous_schedule"]] == [
        "2026-11-18T16:45:00+07:00",
        "2026-11-18T17:00:00+07:00",  # slot 0 đang chạy lúc 17:07 (NEW-N09)
    ]
    assert snapshot["snapshot_time"] == "2026-11-18T17:00:00+07:00"
    assert snapshot["tariffs"][0]["start_time"] == "2026-11-18T17:00:00+07:00"
    assert snapshot["tariffs"][-1]["end_time"] == (
        datetime(2026, 11, 19, 17, 0, tzinfo=TZ)
    ).isoformat(timespec="seconds")


@pytest.mark.parametrize(
    ("provided", "expected"),
    [
        (datetime(2026, 11, 18, 16, 23, 48, tzinfo=TZ), datetime(2026, 11, 18, 16, 15, tzinfo=TZ)),
        (datetime(2026, 11, 18, 16, 15, 0, tzinfo=TZ), datetime(2026, 11, 18, 16, 15, tzinfo=TZ)),
        (datetime(2026, 11, 18, 23, 59, 59, tzinfo=TZ), datetime(2026, 11, 18, 23, 45, tzinfo=TZ)),
    ],
)
def test_snapshot_floors_to_quarter_hour_and_tariffs_cover_slot_zero(provided, expected):
    snapshot = build_cluster_snapshot(SnapshotCursor(), 7, 42, snapshot_time=provided)

    expected_start = expected.isoformat(timespec="seconds")
    expected_end = (expected + timedelta(hours=24)).isoformat(timespec="seconds")
    assert snapshot["snapshot_time"] == expected_start
    assert snapshot["stations"][0]["open_time"] == expected_start
    assert snapshot["tariffs"][0]["start_time"] == expected_start
    assert snapshot["tariffs"][-1]["end_time"] == expected_end


def test_pick_request_result_matches_numeric_and_string_ids():
    body = {"request_results": [{"request_id": "31", "shortfall_kwh": 1.25}]}

    assert pick_request_result(body, 31) == {"request_id": "31", "shortfall_kwh": 1.25}
    with pytest.raises(LookupError, match="request_id=32"):
        pick_request_result(body, 32)


# EV-N01: giờ mở cửa lặp theo ngày và SOC tại snapshot.
from backend.ai_contract import _station_intervals, snapshot_soc_pct  # noqa: E402


def _station(open_time, close_time, is_24h=False):
    return {"station_id": 10, "open_time": open_time, "close_time": close_time, "is_24h": is_24h}


def test_station_intervals_repeat_daily_inside_horizon():
    start = datetime(2026, 11, 18, 8, 0, tzinfo=TZ)
    end = start + timedelta(hours=24)
    assert _station_intervals(_station(time(6), time(22)), start, end) == [
        (start, datetime(2026, 11, 18, 22, 0, tzinfo=TZ)),
        (datetime(2026, 11, 19, 6, 0, tzinfo=TZ), end),
    ]


def test_station_intervals_handle_overnight_and_24h():
    start = datetime(2026, 11, 18, 20, 0, tzinfo=TZ)
    end = start + timedelta(hours=24)
    assert _station_intervals(_station(time(18), time(2)), start, end) == [
        (start, datetime(2026, 11, 19, 2, 0, tzinfo=TZ)),
        (datetime(2026, 11, 19, 18, 0, tzinfo=TZ), end),
    ]
    assert _station_intervals(_station(time(0), time(0), True), start, end) == [(start, end)]
    # open == close nhưng không gắn cờ 24h: các ngày liền nhau được gộp thành một khoảng.
    assert _station_intervals(_station(time(0), time(0)), start, end) == [(start, end)]


def test_snapshot_sends_open_intervals_for_non_24h_station(monkeypatch):
    cursor = SnapshotCursor()
    original = cursor.execute

    def execute(query, params=()):
        original(query, params)
        if "FROM charging_station" in " ".join(query.split()):
            cursor.many = [{**cursor.many[0], "open_time": time(6), "close_time": time(22), "is_24h": False}]

    cursor.execute = execute
    snapshot = build_cluster_snapshot(cursor, 7, 42, snapshot_time=datetime(2026, 11, 18, 17, 7, tzinfo=TZ))
    station = snapshot["stations"][0]
    assert station["open_time"] is None and station["close_time"] is None
    assert station["open_intervals"] == [
        {"start_time": "2026-11-18T17:00:00+07:00", "end_time": "2026-11-18T22:00:00+07:00"},
        {"start_time": "2026-11-19T06:00:00+07:00", "end_time": "2026-11-19T17:00:00+07:00"},
    ]


def test_snapshot_soc_pct_uses_eta_and_caps_at_100():
    # 20% + 10 kWh lưới × 0,9 / 60 kWh = 35%.
    assert snapshot_soc_pct(Decimal("20"), Decimal("10"), Decimal("60"), Decimal("0.9")) == pytest.approx(35)
    assert snapshot_soc_pct(90, 100, 60, 0.9) == 100
    assert snapshot_soc_pct(20, 0, 60, None) == 20
    assert snapshot_soc_pct(None, 10, 60, 0.9) is None
    assert snapshot_soc_pct(20, 10, 0, 0.9) is None


def test_snapshot_sends_current_soc_and_eta():
    cursor = SnapshotCursor()
    original = cursor.execute

    def execute(query, params=()):
        original(query, params)
        if "FROM charging_request cr" in " ".join(query.split()):
            cursor.many = [{**cursor.many[0], "soc_now": Decimal("20"), "eta": Decimal("0.900")}]

    cursor.execute = execute
    snapshot = build_cluster_snapshot(cursor, 7, 42, snapshot_time=datetime(2026, 11, 18, 17, 7, tzinfo=TZ))
    request = snapshot["requests"][0]
    # 20% + 2,5 kWh × 0,9 / 60 kWh = 23,75%.
    assert request["current_soc_pct"] == pytest.approx(23.75)
    assert request["eta"] == pytest.approx(0.9)
