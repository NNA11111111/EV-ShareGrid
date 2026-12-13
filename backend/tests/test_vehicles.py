"""Garage /api/v1/vehicles trên PostgreSQL thật (ticket 14: EV-T06b, NEW-T16, NEW-T19)."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app

CLIENT = TestClient(app)
USER_ID = 7
OTHER_USER_ID = 8
CAR_MODEL = 1
CAR_MODEL_2 = 2
BIKE_MODEL = 3
VN = timezone(timedelta(hours=7))


@pytest.fixture
def garage(pg_database_url, db_conn):
    """Hai user, hai mẫu ô tô + một mẫu xe máy, một trạm để gắn request."""
    close_pool()
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (user_id, role, full_name, email) VALUES "
            "(%s, 'USER', 'Anh Driver', 'driver7@sharegrid.vn'), "
            "(%s, 'USER', 'Chị Khác', 'driver8@sharegrid.vn')",
            (USER_ID, OTHER_USER_ID),
        )
        cur.execute(
            "INSERT INTO vehicle_model (model_id, brand, model_name, vehicle_type, connector_type, "
            "battery_kwh, max_kw) VALUES "
            "(%s, 'VinFast', 'VF 5 Plus', 'CAR', 'CCS2', 37.23, 50), "
            "(%s, 'VinFast', 'VF 8 Eco', 'CAR', 'CCS2', 87.7, 150), "
            "(%s, 'VinFast', 'Feliz S', 'MOTORBIKE', 'AC_HOME', 3.5, 1.2)",
            (CAR_MODEL, CAR_MODEL_2, BIKE_MODEL),
        )
        cur.execute(
            "INSERT INTO grid_cluster (cluster_id, name, province, grid_limit_kw) "
            "VALUES (1, 'Hải Châu – Trung tâm', 'Đà Nẵng', 500)"
        )
        cur.execute(
            "INSERT INTO charging_station (station_id, cluster_id, name, address, province, "
            "station_power_kw, status, verified) VALUES "
            "(10, 1, 'ShareGrid Bạch Đằng', 'Bạch Đằng', 'Đà Nẵng', 22, 'ACTIVE', TRUE)"
        )
    db_conn.commit()
    app.dependency_overrides[get_current_user] = lambda: AuthUser(
        user_id=USER_ID, role="USER", email="driver7@sharegrid.vn", full_name="Anh Driver"
    )
    yield db_conn
    app.dependency_overrides.pop(get_current_user, None)
    close_pool()


def _add_vehicle(plate="43A-123.45", model_id=CAR_MODEL, **extra):
    resp = CLIENT.post("/api/v1/vehicles", json={"model_id": model_id, "license_plate": plate, **extra})
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]


def _add_request(db_conn, vehicle_id, status):
    arrival = datetime(2026, 12, 11, 8, 0, tzinfo=VN)
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO charging_request (user_id, vehicle_id, cluster_id, station_id, arrival_time, "
            "departure_time, soc_now, soc_target, battery_kwh_snapshot, max_kw_snapshot, "
            "energy_needed_kwh, status) VALUES (%s, %s, 1, 10, %s, %s, 20, 80, 37.23, 50, 24.8, %s) "
            "RETURNING request_id",
            (USER_ID, vehicle_id, arrival, arrival + timedelta(hours=3), status),
        )
        request_id = cur.fetchone()[0]
    db_conn.commit()
    return request_id


def _plates():
    resp = CLIENT.get("/api/v1/vehicles")
    assert resp.status_code == 200
    return [row["plate_number"] for row in resp.json()["data"]]


# --- Biển số -----------------------------------------------------------------


def test_create_stores_canonical_car_plate(garage):
    vehicle = _add_vehicle(" 43a 123.45 ")
    assert vehicle["plate_number"] == "43A-123.45"
    assert vehicle["license_plate"] == "43A-123.45"
    assert vehicle["is_default"] is True


def test_create_stores_canonical_motorbike_plate(garage):
    vehicle = _add_vehicle("43b1-12345", model_id=BIKE_MODEL)
    assert vehicle["plate_number"] == "43-B1 123.45"


@pytest.mark.parametrize(
    ("plate", "model_id"),
    [
        ("43A-123.45" + "9" * 30, CAR_MODEL),
        ("not a plate", CAR_MODEL),
        ("43-B1 123.45", CAR_MODEL),
        ("43A-123.45", BIKE_MODEL),
        ("   ", CAR_MODEL),
    ],
)
def test_create_rejects_invalid_plate_with_422_vietnamese_contract(garage, plate, model_id):
    resp = CLIENT.post("/api/v1/vehicles", json={"model_id": model_id, "license_plate": plate})

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "INVALID_LICENSE_PLATE"
    assert "Biển số" in detail["message"]
    assert detail["suggestions"]
    assert _plates() == []


def test_create_duplicate_plate_in_any_spelling_is_409(garage):
    _add_vehicle("43A-123.45")
    resp = CLIENT.post("/api/v1/vehicles", json={"model_id": CAR_MODEL, "license_plate": "43a12345"})

    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "PLATE_ALREADY_REGISTERED"


def test_patch_plate_is_validated_and_normalized(garage):
    vehicle = _add_vehicle("43A-123.45")
    url = f"/api/v1/vehicles/{vehicle['vehicle_id']}"

    bad = CLIENT.patch(url, json={"license_plate": "x" * 40})
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "INVALID_LICENSE_PLATE"

    ok = CLIENT.patch(url, json={"plate_number": "43a-678.90"})
    assert ok.status_code == 200
    assert ok.json()["data"]["plate_number"] == "43A-678.90"


def test_patch_to_motorbike_model_requires_motorbike_plate(garage):
    vehicle = _add_vehicle("43A-123.45")
    url = f"/api/v1/vehicles/{vehicle['vehicle_id']}"

    resp = CLIENT.patch(url, json={"model_id": BIKE_MODEL})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "INVALID_LICENSE_PLATE"

    resp = CLIENT.patch(url, json={"model_id": BIKE_MODEL, "license_plate": "43-B1 123.45"})
    assert resp.status_code == 200
    assert resp.json()["data"]["vehicle_type"] == "MOTORBIKE"


# --- Xóa xe = lưu trữ (NEW-T16) ---------------------------------------------


def test_delete_vehicle_with_history_archives_it_and_keeps_requests(garage):
    first = _add_vehicle("43A-123.45")
    second = _add_vehicle("43A-678.90")
    done_id = _add_request(garage, first["vehicle_id"], "DONE")
    _add_request(garage, first["vehicle_id"], "CANCELLED")

    resp = CLIENT.delete(f"/api/v1/vehicles/{first['vehicle_id']}")

    assert resp.status_code == 200
    assert _plates() == ["43A-678.90"]
    remaining = CLIENT.get("/api/v1/vehicles").json()["data"][0]
    assert remaining["vehicle_id"] == second["vehicle_id"]
    assert remaining["is_default"] is True
    me = CLIENT.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert [v["vehicle_id"] for v in me.json()["vehicles"]] == [second["vehicle_id"]]
    history = CLIENT.get("/api/v1/requests/me").json()["data"]
    assert {(r["request_id"], r["vehicle_id"], r["status"]) for r in history} >= {
        (done_id, first["vehicle_id"], "DONE")
    }


def test_archived_vehicle_is_gone_for_patch_delete_and_its_plate_can_be_reused(garage):
    vehicle = _add_vehicle("43A-123.45")
    _add_request(garage, vehicle["vehicle_id"], "DONE")
    url = f"/api/v1/vehicles/{vehicle['vehicle_id']}"
    assert CLIENT.delete(url).status_code == 200

    assert CLIENT.patch(url, json={"nickname": "Ma"}).status_code == 404
    assert CLIENT.delete(url).status_code == 404
    again = _add_vehicle("43A-123.45")
    assert again["vehicle_id"] != vehicle["vehicle_id"]
    assert again["is_default"] is True


@pytest.mark.parametrize("status", ["PENDING", "SCHEDULED", "CONFIRMED", "CHARGING"])
def test_delete_vehicle_with_active_request_is_409(garage, status):
    vehicle = _add_vehicle("43A-123.45")
    _add_request(garage, vehicle["vehicle_id"], status)

    resp = CLIENT.delete(f"/api/v1/vehicles/{vehicle['vehicle_id']}")

    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "VEHICLE_HAS_ACTIVE_REQUEST"
    assert _plates() == ["43A-123.45"]


def test_cannot_touch_other_users_vehicle(garage):
    with garage.cursor() as cur:
        cur.execute(
            "INSERT INTO vehicle (user_id, model_id, plate_number) VALUES (%s, %s, '43A-555.55') "
            "RETURNING vehicle_id",
            (OTHER_USER_ID, CAR_MODEL),
        )
        other_id = cur.fetchone()[0]
    garage.commit()

    assert CLIENT.delete(f"/api/v1/vehicles/{other_id}").status_code == 404
    assert CLIENT.patch(f"/api/v1/vehicles/{other_id}", json={"nickname": "x"}).status_code == 404


# --- Đổi mẫu xe khi có request active (NEW-T19) ------------------------------


@pytest.mark.parametrize("status", ["PENDING", "SCHEDULED", "CONFIRMED", "CHARGING"])
def test_patch_model_with_active_request_is_409(garage, status):
    vehicle = _add_vehicle("43A-123.45")
    _add_request(garage, vehicle["vehicle_id"], status)

    resp = CLIENT.patch(f"/api/v1/vehicles/{vehicle['vehicle_id']}", json={"model_id": CAR_MODEL_2})

    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "VEHICLE_HAS_ACTIVE_REQUEST"
    assert "mẫu xe" in detail["message"]
    assert CLIENT.get("/api/v1/vehicles").json()["data"][0]["model_id"] == CAR_MODEL


def test_patch_model_allowed_when_only_history_or_same_model(garage):
    vehicle = _add_vehicle("43A-123.45")
    url = f"/api/v1/vehicles/{vehicle['vehicle_id']}"
    _add_request(garage, vehicle["vehicle_id"], "DONE")

    resp = CLIENT.patch(url, json={"model_id": CAR_MODEL_2})
    assert resp.status_code == 200
    assert resp.json()["data"]["model_id"] == CAR_MODEL_2

    _add_request(garage, vehicle["vehicle_id"], "PENDING")
    same = CLIENT.patch(url, json={"model_id": CAR_MODEL_2, "nickname": "Đi làm"})
    assert same.status_code == 200
    assert same.json()["data"]["nickname"] == "Đi làm"


def test_booking_with_archived_vehicle_is_rejected(garage):
    vehicle = _add_vehicle("43A-123.45")
    _add_request(garage, vehicle["vehicle_id"], "DONE")
    assert CLIENT.delete(f"/api/v1/vehicles/{vehicle['vehicle_id']}").status_code == 200

    arrival = datetime.now(VN).replace(microsecond=0) + timedelta(hours=1)
    resp = CLIENT.post(
        "/api/v1/requests",
        json={
            "user_id": USER_ID,
            "vehicle_id": vehicle["vehicle_id"],
            "station_id": 10,
            "arrival_time": arrival.isoformat(),
            "departure_time": (arrival + timedelta(hours=3)).isoformat(),
            "soc_now": 20,
            "soc_target": 80,
            "idempotency_key": "archived-vehicle-1",
        },
    )

    assert resp.status_code == 404
