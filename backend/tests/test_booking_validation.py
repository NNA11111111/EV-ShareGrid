"""Ticket 13 (EV-T05, NEW-T18): bốn điều kiện đặt lịch trả 422 có gợi ý; GET /stations chỉ
trạm ACTIVE + verified, có số cổng trống và giá hiện tại; chi tiết trạm không lộ cột nội bộ.
Chạy trên PostgreSQL thật (harness ticket 01)."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from backend import ai_contract
from backend.ai_contract import optimization_horizon
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.tests.test_seed_constraints import catalog_frames, seeded_db  # noqa: F401 (fixture)
from backend.tests.test_tariff_book import EVN_WINDOWS, add_cluster, add_tariffs


TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CLIENT = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


def add_station(cursor, cluster_id, name, ports, *, vehicle_type="ALL", status="ACTIVE",
                verified=True, lat=16.07, lng=108.22, max_session_minutes=360,
                hours=None, price_override=None):
    """Trạm với danh sách cổng (connector_type, status); hours=(open, close) cho trạm không 24h."""
    opens, closes = hours or (time(0), time(23, 59))
    cursor.execute(
        "INSERT INTO charging_station (cluster_id, owner_id, name, address, province, "
        "supported_vehicle_type, status, verified, station_power_kw, lat, lng, max_session_minutes, "
        "is_24h, open_time, close_time, price_override_vnd_kwh, ocpp_id, qa_notes) "
        "VALUES (%s, NULL, %s, 'Đà Nẵng', 'Đà Nẵng', %s, %s, %s, 22, %s, %s, %s, %s, %s, %s, %s, "
        "'OCPP_SECRET', 'ghi chú nội bộ') RETURNING station_id",
        (cluster_id, name, vehicle_type, status, verified, lat, lng, max_session_minutes,
         hours is None, opens, closes, price_override),
    )
    station_id = cursor.fetchone()[0]
    port_ids = []
    for index, (connector, port_status) in enumerate(ports, start=1):
        on_off = connector == "AC_HOME"
        cursor.execute(
            "INSERT INTO port (station_id, port_code, connector_type, control_type, status, "
            "min_power_kw, max_power_kw) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING port_id",
            (station_id, f"P{index}", connector, "ON_OFF_SWITCH" if on_off else "CONTINUOUS",
             port_status, 1.0 if on_off else 0, 1.0 if on_off else 11),
        )
        port_ids.append(cursor.fetchone()[0])
    return station_id, port_ids


def add_driver(cursor, email, *, vehicle_type, connector, plate):
    cursor.execute(
        "INSERT INTO app_user (role, full_name, email) VALUES ('USER', 'Người lái', %s) RETURNING user_id",
        (email,),
    )
    user_id = cursor.fetchone()[0]
    battery, max_kw = (3.5, 1.0) if vehicle_type == "MOTORBIKE" else (37.23, 11)
    cursor.execute(
        "INSERT INTO vehicle_model (brand, model_name, vehicle_type, connector_type, battery_kwh, max_kw) "
        "VALUES ('VinFast', %s, %s, %s, %s, %s) RETURNING model_id",
        (f"Mẫu {plate}", vehicle_type, connector, battery, max_kw),
    )
    model_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO vehicle (user_id, model_id, plate_number) VALUES (%s, %s, %s) RETURNING vehicle_id",
        (user_id, model_id, plate),
    )
    return user_id, cursor.fetchone()[0]


@pytest.fixture
def no_ai(monkeypatch):
    """Booking hợp lệ không được tới đây trong các test 422; gọi AI là lỗi."""
    calls = []
    monkeypatch.setattr(ai_contract, "_call_ai", lambda snapshot: calls.append(snapshot))
    return calls


def book(driver, station_id, arrival, departure, key="booking-1"):
    user_id, vehicle_id = driver
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "Khách")
    return CLIENT.post("/api/v1/requests", json={
        "user_id": user_id,
        "vehicle_id": vehicle_id,
        "station_id": station_id,
        "arrival_time": arrival.isoformat(),
        "departure_time": departure.isoformat(),
        "soc_now": 20,
        "soc_target": 80,
        "idempotency_key": key,
    })


def my_requests(driver):
    user_id, _ = driver
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "Khách")
    return CLIENT.get("/api/v1/requests/me").json()["data"]


def soon():
    slot0, _ = optimization_horizon()
    return slot0 + timedelta(hours=1)


def test_motorbike_ac_home_at_a_ccs2_station_is_rejected_with_compatible_station_suggestions(db_conn, no_ai):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        ccs2_station, _ = add_station(cursor, cluster_id, "Trạm CCS2", [("CCS2", "ACTIVE")])
        car_only_ac, _ = add_station(cursor, cluster_id, "Ổ AC chỉ ô tô", [("AC_HOME", "ACTIVE")],
                                     vehicle_type="CAR")
        far_bike, _ = add_station(cursor, cluster_id, "Bãi xe máy xa", [("AC_HOME", "ACTIVE")],
                                  vehicle_type="MOTORBIKE", lat=16.20, lng=108.22)
        near_bike, _ = add_station(cursor, cluster_id, "Bãi xe máy gần", [("AC_HOME", "ACTIVE")],
                                   vehicle_type="MOTORBIKE", lat=16.071, lng=108.22)
        pending_bike, _ = add_station(cursor, cluster_id, "Bãi chờ duyệt", [("AC_HOME", "ACTIVE")],
                                      status="PENDING", verified=False)
        bike = add_driver(cursor, "bike@sharegrid.vn", vehicle_type="MOTORBIKE", connector="AC_HOME",
                          plate="43-B1 123.45")
    db_conn.commit()
    arrival = soon()

    response = book(bike, ccs2_station, arrival, arrival + timedelta(hours=3))

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "CONNECTOR_MISMATCH"
    assert "AC_HOME" in detail["message"]
    assert detail["details"]["vehicle_connector"] == "AC_HOME"
    assert detail["details"]["station_connectors"] == ["CCS2"]
    suggested = [s["station_id"] for s in detail["suggestions"] if s["type"] == "STATION"]
    assert suggested == [near_bike, far_bike]  # gần trạm đã chọn trước
    assert car_only_ac not in suggested and pending_bike not in suggested
    first = detail["suggestions"][0]
    assert first["name"] == "Bãi xe máy gần"
    assert first["distance_km"] < 1
    assert my_requests(bike) == []
    assert no_ai == []


@pytest.fixture
def car_world(db_conn):
    """Một cụm có biểu giá và một ô tô Type2."""
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        car = add_driver(cursor, "car@sharegrid.vn", vehicle_type="CAR", connector="Type2",
                         plate="43A-555.55")
    db_conn.commit()
    return cluster_id, car


def test_station_whose_matching_ports_are_all_under_maintenance_is_rejected(db_conn, car_world, no_ai):
    cluster_id, car = car_world
    with db_conn.cursor() as cursor:
        broken, _ = add_station(cursor, cluster_id, "Trạm hỏng", [("Type2", "MAINTENANCE"), ("CCS2", "ACTIVE")])
        working, _ = add_station(cursor, cluster_id, "Trạm chạy", [("Type2", "ACTIVE")])
    db_conn.commit()
    arrival = soon()

    response = book(car, broken, arrival, arrival + timedelta(hours=2))

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "PORT_UNAVAILABLE"
    assert detail["details"]["ports"] == [{"port_code": "P1", "status": "MAINTENANCE"}]
    assert [s["station_id"] for s in detail["suggestions"]] == [working]


def test_car_at_a_motorbike_only_station_is_rejected(db_conn, car_world, no_ai):
    cluster_id, car = car_world
    with db_conn.cursor() as cursor:
        bikes_only, _ = add_station(cursor, cluster_id, "Bãi xe máy", [("Type2", "ACTIVE")],
                                    vehicle_type="MOTORBIKE")
        mixed, _ = add_station(cursor, cluster_id, "Bãi chung", [("Type2", "ACTIVE")])
    db_conn.commit()
    arrival = soon()

    response = book(car, bikes_only, arrival, arrival + timedelta(hours=2))

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "VEHICLE_TYPE_MISMATCH"
    assert detail["details"] == {"vehicle_type": "CAR", "station_vehicle_type": "MOTORBIKE"}
    assert "xe máy" in detail["message"]
    assert [s["station_id"] for s in detail["suggestions"]] == [mixed]


def test_booking_past_closing_time_is_rejected_with_a_window_that_ends_at_closing(db_conn, car_world, no_ai):
    cluster_id, car = car_world
    arrival = soon()
    opens, closes = (arrival - timedelta(hours=1)).time(), (arrival + timedelta(hours=1)).time()
    with db_conn.cursor() as cursor:
        office, _ = add_station(cursor, cluster_id, "Trạm giờ hành chính", [("Type2", "ACTIVE")],
                                hours=(opens, closes))
        all_day, _ = add_station(cursor, cluster_id, "Trạm 24h", [("Type2", "ACTIVE")])
        add_station(cursor, cluster_id, "Trạm cũng đóng sớm", [("Type2", "ACTIVE")], hours=(opens, closes))
    db_conn.commit()

    response = book(car, office, arrival, arrival + timedelta(hours=2))

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "OUTSIDE_OPENING_HOURS"
    assert detail["details"] == {
        "is_24h": False, "open_time": opens.strftime("%H:%M"), "close_time": closes.strftime("%H:%M"),
    }
    window, *stations = detail["suggestions"]
    assert window == {
        "type": "TIME_WINDOW",
        "station_id": office,
        "arrival_time": arrival.isoformat(),
        "departure_time": (arrival + timedelta(hours=1)).isoformat(),
    }
    assert window["arrival_time"].endswith("+07:00")
    assert [s["station_id"] for s in stations] == [all_day]

    # Khung giờ gợi ý qua được bốn điều kiện (AI giả trả None nên lượt tối ưu lỗi, không phải 422).
    retry = book(car, office, datetime.fromisoformat(window["arrival_time"]),
                 datetime.fromisoformat(window["departure_time"]), key="booking-retry")
    assert retry.status_code != 422, retry.text


def test_booking_before_opening_suggests_the_opening_window(db_conn, car_world, no_ai):
    cluster_id, car = car_world
    arrival = soon()
    opening = arrival + timedelta(hours=2)
    with db_conn.cursor() as cursor:
        office, _ = add_station(cursor, cluster_id, "Trạm mở muộn", [("Type2", "ACTIVE")],
                                hours=(opening.time(), (opening + timedelta(hours=8)).time()))
    db_conn.commit()

    response = book(car, office, arrival, arrival + timedelta(hours=3))

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "OUTSIDE_OPENING_HOURS"
    assert detail["suggestions"] == [{
        "type": "TIME_WINDOW",
        "station_id": office,
        "arrival_time": opening.isoformat(),
        "departure_time": (opening + timedelta(hours=3)).isoformat(),
    }]


def test_stay_longer_than_max_session_minutes_is_rejected(db_conn, car_world, no_ai):
    cluster_id, car = car_world
    with db_conn.cursor() as cursor:
        short, _ = add_station(cursor, cluster_id, "Trạm 1 giờ", [("Type2", "ACTIVE")], max_session_minutes=60)
        long_stay, _ = add_station(cursor, cluster_id, "Trạm 6 giờ", [("Type2", "ACTIVE")])
    db_conn.commit()
    arrival = soon()

    response = book(car, short, arrival, arrival + timedelta(hours=2))

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "SESSION_TOO_LONG"
    assert detail["details"] == {"max_session_minutes": 60, "requested_minutes": 120}
    assert detail["suggestions"] == [
        {
            "type": "TIME_WINDOW",
            "station_id": short,
            "arrival_time": arrival.isoformat(),
            "departure_time": (arrival + timedelta(hours=1)).isoformat(),
        },
        {
            "type": "STATION",
            "station_id": long_stay,
            "cluster_id": cluster_id,
            "name": "Trạm 6 giờ",
            "address": "Đà Nẵng",
            "distance_km": 0.0,
            "connector_type": "Type2",
            "compatible_ports": 1,
        },
    ]
    assert my_requests(car) == []


# --- GET /stations, GET /stations/{id} -----------------------------------------------------


def evn_price_now():
    """Giá EVN mẫu (EVN_WINDOWS) tại lúc này, tra tay theo bảng — không qua tariff_book."""
    now = datetime.now(TZ)
    day_type = "SUNDAY" if now.weekday() == 6 else "MON_SAT"
    clock = now.strftime("%H:%M")
    for kind, band, start, end, price in EVN_WINDOWS:
        if kind == day_type and start <= clock < end:
            return band, float(price)
    raise AssertionError(clock)


def test_station_list_shows_only_active_verified_stations_with_free_ports_and_current_price(db_conn):
    from backend.tests.test_tariff_book import add_request, add_slots

    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        busy, busy_ports = add_station(cursor, cluster_id, "Trạm đang sạc",
                                       [("Type2", "ACTIVE"), ("Type2", "ACTIVE"), ("CCS2", "MAINTENANCE")])
        override, _ = add_station(cursor, cluster_id, "Trạm giá riêng", [("CCS2", "ACTIVE")], price_override=5000)
        pending, _ = add_station(cursor, cluster_id, "Trạm chờ duyệt", [("Type2", "ACTIVE")],
                                 status="PENDING", verified=False)
        unverified, _ = add_station(cursor, cluster_id, "Trạm chưa xác minh", [("Type2", "ACTIVE")],
                                    verified=False)
        slot0, _ = optimization_horizon()
        _user, request_id = add_request(cursor, cluster_id, busy, arrival=slot0, departure=slot0 + timedelta(hours=2))
        add_slots(cursor, request_id, busy_ports[0], slot0, 2)
    db_conn.commit()

    response = CLIENT.get("/api/v1/stations")

    assert response.status_code == 200, response.text
    rows = {row["station_id"]: row for row in response.json()["data"]}
    assert set(rows) == {busy, override}
    assert pending not in rows and unverified not in rows
    band, price = evn_price_now()
    assert rows[busy]["status"] == "ACTIVE" and rows[busy]["verified"] is True
    assert rows[busy]["port_count"] == 3
    assert rows[busy]["active_ports"] == 2
    assert rows[busy]["free_ports"] == 1
    assert rows[busy]["connector_types"] == ["Type2"]
    assert rows[busy]["current_price_vnd"] == price
    assert rows[busy]["current_tariff_tier"] == band
    assert rows[override]["current_price_vnd"] == 5000
    assert rows[override]["free_ports"] == 1
    assert "owner_id" not in rows[busy] and "qa_notes" not in rows[busy]
    # Ngay cả khi hỏi trạng thái khác, danh sách công khai vẫn chỉ có trạm đã duyệt.
    asked_pending = CLIENT.get("/api/v1/stations", params={"status": "PENDING"}).json()["data"]
    assert {row["station_id"] for row in asked_pending} <= {busy, override}


def test_station_list_filters_by_connector_and_vehicle_type(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        car_ccs2, _ = add_station(cursor, cluster_id, "Ô tô CCS2", [("CCS2", "ACTIVE")], vehicle_type="CAR")
        bike_ac, _ = add_station(cursor, cluster_id, "Xe máy AC", [("AC_HOME", "ACTIVE")], vehicle_type="MOTORBIKE")
        mixed, _ = add_station(cursor, cluster_id, "Chung", [("CCS2", "ACTIVE"), ("AC_HOME", "MAINTENANCE")])
    db_conn.commit()

    def ids(**params):
        response = CLIENT.get("/api/v1/stations", params=params)
        assert response.status_code == 200, response.text
        return {row["station_id"] for row in response.json()["data"]}

    assert ids(connector_type="CCS2") == {car_ccs2, mixed}
    assert ids(connector_type="AC_HOME") == {bike_ac}  # cổng AC_HOME của trạm chung đang bảo trì
    assert ids(vehicle_type="MOTORBIKE") == {bike_ac, mixed}
    assert ids(vehicle_type="CAR", connector_type="CCS2") == {car_ccs2, mixed}
    assert CLIENT.get("/api/v1/stations", params={"connector_type": "USB"}).status_code == 422


def test_station_list_returns_503_without_csv_data_when_the_database_is_down(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody:nothing@127.0.0.1:1/none?connect_timeout=2")
    close_pool()

    response = CLIENT.get("/api/v1/stations")

    assert response.status_code == 503
    body = response.json()
    assert body["detail"]["code"] == "DATABASE_UNAVAILABLE"
    assert "data" not in body


def test_station_detail_lists_ports_without_internal_columns_and_hides_unverified_stations(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station, _ = add_station(cursor, cluster_id, "Trạm công khai", [("Type2", "ACTIVE"), ("CCS2", "OFFLINE")])
        pending, _ = add_station(cursor, cluster_id, "Trạm chờ duyệt", [("Type2", "ACTIVE")],
                                 status="PENDING", verified=False)
    db_conn.commit()

    response = CLIENT.get(f"/api/v1/stations/{station}")
    hidden = CLIENT.get(f"/api/v1/stations/{pending}")

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    for internal in ("owner_id", "qa_notes", "ocpp_id", "phone", "location"):
        assert internal not in data
    assert data["name"] == "Trạm công khai"
    assert data["max_session_minutes"] == 360
    assert data["current_price_vnd"] == evn_price_now()[1]
    assert [(p["port_code"], p["connector_type"], p["status"]) for p in data["ports"]] == [
        ("P1", "Type2", "ACTIVE"), ("P2", "CCS2", "OFFLINE"),
    ]
    assert set(data["ports"][0]) == {
        "port_id", "port_code", "connector_type", "control_type", "status",
        "min_power_kw", "max_power_kw", "expected_back_at", "source_type",
    }
    # Nhãn nguồn (migration 340) là thông tin công khai để app phân biệt số liệu giả định.
    assert data["ports"][0]["source_type"] == "SURVEY"
    assert data["field_sources"] == {}
    assert hidden.status_code == 404
    assert hidden.json()["detail"]["code"] == "STATION_NOT_FOUND"


# --- Dữ liệu seed thật (catalog + DEMO_SEED) ------------------------------------------------


def test_seeded_catalog_hides_pending_stations_and_rejects_motorbike_at_a_station_without_ac_home(
    seeded_db, db_conn, no_ai
):
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT station_id FROM charging_station WHERE status = 'PENDING'")
        pending = {row[0] for row in cursor.fetchall()}
        cursor.execute(
            """
            SELECT u.user_id, v.vehicle_id FROM app_user u
            JOIN vehicle v ON v.user_id = u.user_id JOIN vehicle_model vm ON vm.model_id = v.model_id
            WHERE u.role = 'USER' AND vm.vehicle_type = 'MOTORBIKE' AND vm.connector_type = 'AC_HOME'
            ORDER BY v.vehicle_id LIMIT 1
            """
        )
        bike = cursor.fetchone()
        cursor.execute(
            """
            SELECT s.station_id FROM charging_station s
            -- Catalog EV-A02 suy loại xe từ cổng: trạm không có AC_HOME là trạm CAR.
            WHERE s.status = 'ACTIVE' AND s.verified
              AND EXISTS (SELECT 1 FROM port p WHERE p.station_id = s.station_id AND p.connector_type = 'CCS2')
              AND NOT EXISTS (SELECT 1 FROM port p WHERE p.station_id = s.station_id
                              AND p.connector_type = 'AC_HOME')
            ORDER BY s.station_id LIMIT 1
            """
        )
        no_ac_home = cursor.fetchone()[0]
    db_conn.rollback()
    assert pending, "catalog khảo sát có trạm PENDING"
    assert bike, "seed demo có xe máy AC_HOME"

    listed = CLIENT.get("/api/v1/stations").json()["data"]
    assert listed and not pending & {row["station_id"] for row in listed}
    assert all(row["status"] == "ACTIVE" and row["verified"] for row in listed)
    assert all("free_ports" in row and "current_price_vnd" in row for row in listed)
    arrival = soon()

    response = book(tuple(bike), no_ac_home, arrival, arrival + timedelta(hours=3), key="seed-bike")

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "CONNECTOR_MISMATCH"
    assert [s for s in detail["suggestions"] if s["type"] == "STATION"]
