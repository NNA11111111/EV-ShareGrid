"""Một nguồn biểu giá (ticket 06): /tariffs, lịch của request, snapshot AI và PUT admin
cùng đọc bảng tariff_window qua backend.tariff_book. Chạy trên PostgreSQL thật."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app


TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CLIENT = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)

EVN_WINDOWS = (
    ("MON_SAT", "OFF_PEAK", "00:00", "06:00", 1620),
    ("MON_SAT", "NORMAL", "06:00", "17:30", 2700),
    ("MON_SAT", "PEAK", "17:30", "22:30", 4212),
    ("MON_SAT", "NORMAL", "22:30", "24:00", 2700),
    ("SUNDAY", "OFF_PEAK", "00:00", "06:00", 1620),
    ("SUNDAY", "NORMAL", "06:00", "24:00", 2700),
)


def add_cluster(cursor, name="Hải Châu – Trung tâm", status="ACTIVE"):
    cursor.execute(
        "INSERT INTO grid_cluster (name, province, grid_limit_kw, status) "
        "VALUES (%s, 'Đà Nẵng', 500, %s) RETURNING cluster_id",
        (name, status),
    )
    return cursor.fetchone()[0]


def add_tariffs(cursor, cluster_id, windows=EVN_WINDOWS, *, scale=1.0, valid_from="2026-11-01"):
    for day_type, band, start, end, price in windows:
        cursor.execute(
            "INSERT INTO tariff_window (cluster_id, day_type, band, start_time, end_time, "
            "price_vnd_kwh, valid_from) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (cluster_id, day_type, band, start, end, price * scale, valid_from),
        )


def test_tariffs_endpoint_returns_the_asked_cluster_and_defaults_to_the_first_active(db_conn):
    with db_conn.cursor() as cursor:
        add_cluster(cursor, "Cụm tạm ngưng", status="INACTIVE")
        first_active = add_cluster(cursor)
        second = add_cluster(cursor, "Sơn Trà – Ven biển")
        add_tariffs(cursor, first_active)
        add_tariffs(cursor, second, scale=2)
    db_conn.commit()

    asked = CLIENT.get("/api/v1/tariffs", params={"cluster_id": second, "date": "2026-12-10"})
    default = CLIENT.get("/api/v1/tariffs", params={"date": "2026-12-10"})

    assert asked.status_code == 200, asked.text
    body = asked.json()
    assert body["status"] == "success"
    assert body["cluster_id"] == second
    assert body["count"] == 24 and len(body["data"]) == 24
    assert body["data"][2] == {
        "hour": 2, "start_time": "02:00", "end_time": "03:00",
        "tariff_tier": "OFF_PEAK", "vnd_per_kwh": 3240.0,
    }
    assert body["data"][19]["tariff_tier"] == "PEAK"
    assert body["data"][19]["vnd_per_kwh"] == 8424.0
    assert body["rates"] == {"OFF_PEAK": 3240.0, "NORMAL": 5400.0, "PEAK": 8424.0}

    assert default.status_code == 200, default.text
    assert default.json()["cluster_id"] == first_active
    assert default.json()["rates"] == {"OFF_PEAK": 1620.0, "NORMAL": 2700.0, "PEAK": 4212.0}


def add_station_with_port(cursor, cluster_id, *, port_kw=7):
    cursor.execute(
        "INSERT INTO charging_station (cluster_id, name, address, province, status, verified, "
        "station_power_kw, lat, lng) VALUES (%s, 'ShareGrid Bạch Đằng', 'Bạch Đằng', 'Đà Nẵng', "
        "'ACTIVE', TRUE, 22, 16.07, 108.22) RETURNING station_id",
        (cluster_id,),
    )
    station_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO port (station_id, port_code, connector_type, control_type, min_power_kw, "
        "max_power_kw) VALUES (%s, 'P1', 'Type2', 'CONTINUOUS', 0, %s) RETURNING port_id",
        (station_id, port_kw),
    )
    return station_id, cursor.fetchone()[0]


def add_request(cursor, cluster_id, station_id, *, arrival, departure, energy_kwh=7,
                shortfall_kwh=0, max_kw=11, status="SCHEDULED"):
    cursor.execute(
        "INSERT INTO app_user (role, full_name, email) VALUES ('USER', 'Người dùng', %s) "
        "RETURNING user_id",
        (f"user{arrival.timestamp()}@sharegrid.vn",),
    )
    user_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO vehicle_model (brand, model_name, vehicle_type, connector_type, battery_kwh, "
        "max_kw) VALUES ('VinFast', 'VF 5 Plus', 'CAR', 'Type2', 37.23, %s) RETURNING model_id",
        (max_kw,),
    )
    model_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO vehicle (user_id, model_id, plate_number) VALUES (%s, %s, %s) RETURNING vehicle_id",
        (user_id, model_id, f"43A-{int(arrival.timestamp()) % 100000:05d}"),
    )
    vehicle_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO charging_request (user_id, vehicle_id, cluster_id, station_id, arrival_time, "
        "departure_time, soc_now, soc_target, battery_kwh_snapshot, max_kw_snapshot, "
        "energy_needed_kwh, shortfall_kwh, status) "
        "VALUES (%s, %s, %s, %s, %s, %s, 20, 80, 37.23, %s, %s, %s, %s) RETURNING request_id",
        (user_id, vehicle_id, cluster_id, station_id, arrival, departure, max_kw, energy_kwh,
         shortfall_kwh, status),
    )
    return user_id, cursor.fetchone()[0]


def add_slots(cursor, request_id, port_id, first_slot, count, power_kw=7):
    for index in range(count):
        cursor.execute(
            "INSERT INTO schedule (request_id, port_id, slot_start, power_kw, version, is_active) "
            "VALUES (%s, %s, %s, %s, 1, TRUE)",
            (request_id, port_id, first_slot + timedelta(minutes=15 * index), power_kw),
        )


def get_schedule(user_id, request_id):
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "U")
    return CLIENT.get(f"/api/v1/requests/{request_id}/schedule")


def test_schedule_prices_slots_from_cluster_tariff_and_reports_savings_against_charging_now(db_conn):
    # Thứ Năm 10/12/2026: cắm 19:00 (cao điểm 4.212 đ), cần 7 kWh, cổng 7 kW.
    # Lịch xếp 00:00–01:00 hôm sau (thấp điểm 1.620 đ) → 7 × 1.620 = 11.340 đ.
    # Sạc ngay: 19:00–20:00 ở 7 kW → 7 × 4.212 = 29.484 đ; tiết kiệm 18.144 đ.
    arrival = datetime(2026, 12, 10, 19, 0, tzinfo=TZ)
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=arrival, departure=arrival + timedelta(hours=12)
        )
        add_slots(cursor, request_id, port_id, datetime(2026, 12, 11, 0, 0, tzinfo=TZ), 4)
        cursor.execute(
            "INSERT INTO optimization_run (cluster_id, algorithm, status, solve_ms, n_requests) "
            "VALUES (%s, 'MILP_MPC', 'OPTIMAL', 17, 1) RETURNING run_id",
            (cluster_id,),
        )
        cursor.execute(
            "INSERT INTO run_request (run_id, request_id, allocated_kwh, shortfall_kwh, expected_soc, "
            "estimated_cost_vnd, explanation) VALUES (%s, %s, 7, 0, 80, 11340, %s)",
            (cursor.fetchone()[0], request_id, "Được xếp 00:00–01:00 vì giá thấp điểm 1.620 đ/kWh."),
        )
    db_conn.commit()

    response = get_schedule(user_id, request_id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["solver_status"] == "OPTIMAL"
    assert body["algorithm"] == "MILP_MPC"
    assert body["solve_ms"] == 17
    assert body["explanation"] == "Được xếp 00:00–01:00 vì giá thấp điểm 1.620 đ/kWh."
    assert body["fulfillment_pct"] == 100.0
    assert [slot["unit_price_vnd"] for slot in body["slots"]] == [1620.0] * 4
    assert [slot["tariff_tier"] for slot in body["slots"]] == ["OFF_PEAK"] * 4
    assert body["estimated_cost_vnd"] == 11340.0
    assert body["reference_cost_vnd"] == 29484.0
    assert body["savings_vnd"] == 18144.0
    assert body["summary"]["reference_cost_vnd"] == 29484.0
    assert body["summary"]["savings_vnd"] == 18144.0


def test_reference_cost_only_covers_energy_actually_delivered_when_short(db_conn):
    # Cần 7 kWh nhưng thiếu 3,5 kWh → mốc tham chiếu chỉ sạc 3,5 kWh: 19:00–19:30 ở 7 kW
    # (3,5 × 4.212 = 14.742 đ); lịch 2 slot 00:00–00:30 → 3,5 × 1.620 = 5.670 đ.
    arrival = datetime(2026, 12, 10, 19, 0, tzinfo=TZ)
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=arrival,
            departure=arrival + timedelta(hours=12), shortfall_kwh=3.5,
        )
        add_slots(cursor, request_id, port_id, datetime(2026, 12, 11, 0, 0, tzinfo=TZ), 2)
    db_conn.commit()

    body = get_schedule(user_id, request_id).json()

    assert body["estimated_cost_vnd"] == 5670.0
    assert body["reference_cost_vnd"] == 14742.0
    assert body["savings_vnd"] == 9072.0


def test_request_without_slots_has_no_reference_or_savings(db_conn):
    arrival = datetime(2026, 12, 10, 19, 0, tzinfo=TZ)
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, _port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=arrival,
            departure=arrival + timedelta(hours=12), status="PENDING",
        )
    db_conn.commit()

    response = get_schedule(user_id, request_id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["slots"] == []
    assert body["reference_cost_vnd"] is None and body["savings_vnd"] is None
    assert body["summary"]["reference_cost_vnd"] is None and body["summary"]["savings_vnd"] is None


def test_slot_prices_follow_the_tariff_rows_of_the_request_cluster(db_conn):
    arrival = datetime(2026, 12, 10, 19, 0, tzinfo=TZ)
    with db_conn.cursor() as cursor:
        add_tariffs(cursor, add_cluster(cursor, "Cụm khác"))
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id, scale=0.5)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=arrival, departure=arrival + timedelta(hours=12)
        )
        add_slots(cursor, request_id, port_id, datetime(2026, 12, 11, 0, 0, tzinfo=TZ), 4)
    db_conn.commit()

    body = get_schedule(user_id, request_id).json()

    assert [slot["unit_price_vnd"] for slot in body["slots"]] == [810.0] * 4
    assert body["slots"][0]["slot_start"] == "2026-12-11T00:00:00+07:00"
    assert body["estimated_cost_vnd"] == 5670.0


def test_schedule_carries_port_code_and_the_request_fields_the_result_screen_shows(db_conn):
    # Màn kết quả (ticket 23) hiện mã cổng, giờ rời, version và điền sẵn form "Hủy & đặt lại".
    arrival = datetime(2026, 12, 10, 19, 0, tzinfo=TZ)
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=arrival, departure=arrival + timedelta(hours=12)
        )
        add_slots(cursor, request_id, port_id, datetime(2026, 12, 11, 0, 0, tzinfo=TZ), 1)
        cursor.execute("SELECT vehicle_id FROM charging_request WHERE request_id = %s", (request_id,))
        vehicle_id = cursor.fetchone()[0]
    db_conn.commit()

    body = get_schedule(user_id, request_id).json()

    assert body["slots"][0]["port_code"] == "P1"
    assert body["slots"][0]["version"] == 1
    assert body["arrival_time"] == "2026-12-10T19:00:00+07:00"
    assert body["departure_time"] == "2026-12-11T07:00:00+07:00"
    assert body["station_id"] == station_id
    assert body["vehicle_id"] == vehicle_id
    assert body["cluster_id"] == cluster_id
    assert body["soc_now"] == 20.0 and body["soc_target"] == 80.0


def evn_payload(scale=1.0):
    return {"tariffs": [
        {"day_type": day_type, "band": band, "start_time": start, "end_time": end,
         "price_vnd_kwh": price * scale}
        for day_type, band, start, end, price in EVN_WINDOWS
    ]}


@pytest.fixture
def admin_put(monkeypatch):
    from backend.routes import admin

    calls = []
    monkeypatch.setattr(
        admin,
        "enqueue_optimization",
        lambda cursor, cluster_id, trigger_type, **kwargs: calls.append((cluster_id, trigger_type)) or 41,
    )

    def put(cluster_id, payload):
        app.dependency_overrides[get_current_user] = lambda: AuthUser(1, "ADMIN", "admin@sharegrid.vn", "Admin")
        return CLIENT.put(f"/api/v1/admin/clusters/{cluster_id}/tariffs", json=payload)

    put.calls = calls
    return put


def tariff_rows(db_conn, cluster_id):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT price_vnd_kwh, valid_from, valid_to FROM tariff_window "
            "WHERE cluster_id = %s ORDER BY tariff_id",
            (cluster_id,),
        )
        rows = cursor.fetchall()
    db_conn.commit()
    return rows


def test_admin_put_closes_older_rows_and_a_same_day_edit_replaces_the_first(db_conn, admin_put):
    today = datetime.now(TZ).date()
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id, valid_from="2026-11-01")
    db_conn.commit()

    first = admin_put(cluster_id, evn_payload(scale=2))
    second = admin_put(cluster_id, evn_payload(scale=3))

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert admin_put.calls == [(cluster_id, "TARIFF_CHANGED")] * 2
    assert (first.json()["closed_rows"], first.json()["replaced_rows"]) == (6, 0)
    assert (second.json()["closed_rows"], second.json()["replaced_rows"]) == (0, 6)
    rows = tariff_rows(db_conn, cluster_id)
    # Lịch sử trước ngày hiệu lực được đóng; bộ cùng ngày bị thay, không để lại
    # hàng valid_to < valid_from.
    assert len(rows) == 2 * len(EVN_WINDOWS)
    seeded, second_put = rows[:6], rows[6:]
    assert {row[2] for row in seeded} == {today - timedelta(days=1)}
    assert {(row[0], row[1], row[2]) for row in second_put} == {
        (price * 3, today, date(2099, 12, 31)) for *_, price in EVN_WINDOWS
    }
    assert all(row[2] >= row[1] for row in rows)

    current = CLIENT.get("/api/v1/tariffs", params={"cluster_id": cluster_id}).json()
    assert current["rates"]["OFF_PEAK"] == 1620.0 * 3


def test_admin_put_for_today_drops_a_future_set_that_never_took_effect(db_conn, admin_put):
    today = datetime.now(TZ).date()
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id, valid_from="2026-11-01")
    db_conn.commit()

    future = admin_put(cluster_id, {**evn_payload(scale=2), "valid_from": (today + timedelta(days=3)).isoformat()})
    now = admin_put(cluster_id, evn_payload(scale=3))

    assert future.status_code == 200, future.text
    assert now.status_code == 200, now.text
    rows = tariff_rows(db_conn, cluster_id)
    assert len(rows) == 2 * len(EVN_WINDOWS)
    assert all(row[2] >= row[1] for row in rows)
    later = CLIENT.get(
        "/api/v1/tariffs",
        params={"cluster_id": cluster_id, "date": (today + timedelta(days=5)).isoformat()},
    ).json()
    assert later["rates"]["OFF_PEAK"] == 1620.0 * 3


def test_admin_put_rejects_gaps_with_the_shared_error_contract(db_conn, admin_put):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
    db_conn.commit()
    payload = evn_payload()
    payload["tariffs"][0]["end_time"] = "05:00"

    response = admin_put(cluster_id, payload)

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "TARIFF_INVALID"
    assert any("MON_SAT" in error and "05:00" in error for error in detail["details"]["errors"])
    assert admin_put.calls == []
    assert len(tariff_rows(db_conn, cluster_id)) == len(EVN_WINDOWS)


def test_after_admin_put_schedule_snapshot_and_tariffs_agree_on_every_slot_of_the_next_24h(
    db_conn, admin_put
):
    from backend.ai_contract import build_cluster_snapshot, optimization_horizon

    windows = (
        ("MON_SAT", "OFF_PEAK", "00:00", "08:00", 1000),
        ("MON_SAT", "NORMAL", "08:00", "20:15", 2000),
        ("MON_SAT", "PEAK", "20:15", "24:00", 3000),
        ("SUNDAY", "NORMAL", "00:00", "24:00", 2500),
    )
    horizon_start, horizon_end = optimization_horizon()
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=horizon_start, departure=horizon_end,
            energy_kwh=24,
        )
        add_slots(cursor, request_id, port_id, horizon_start, 96, power_kw=1)
    db_conn.commit()

    put = admin_put(cluster_id, {"tariffs": [
        {"day_type": d, "band": b, "start_time": s, "end_time": e, "price_vnd_kwh": p}
        for d, b, s, e, p in windows
    ]})
    assert put.status_code == 200, put.text

    schedule = get_schedule(user_id, request_id).json()
    with db_conn.cursor() as cursor:
        snapshot = build_cluster_snapshot(cursor, cluster_id, 1, snapshot_time=horizon_start)
    db_conn.rollback()
    published = []
    for day in sorted({horizon_start.date(), (horizon_end - timedelta(minutes=1)).date()}):
        body = CLIENT.get(
            "/api/v1/tariffs", params={"cluster_id": cluster_id, "date": day.isoformat()}
        ).json()
        published.extend(body["intervals"])

    def price_in(intervals, instant):
        return next(
            float(item.get("price_vnd_kwh", item.get("vnd_per_kwh")))
            for item in intervals
            if datetime.fromisoformat(item["start_time"]) <= instant < datetime.fromisoformat(item["end_time"])
        )

    assert len(schedule["slots"]) == 96
    for slot in schedule["slots"]:
        instant = datetime.fromisoformat(slot["slot_start"])
        expected = price_in(published, instant)
        assert expected in {1000.0, 2000.0, 3000.0, 2500.0}
        assert slot["unit_price_vnd"] == expected, slot["slot_start"]
        assert price_in(snapshot["tariffs"], instant) == expected, slot["slot_start"]
