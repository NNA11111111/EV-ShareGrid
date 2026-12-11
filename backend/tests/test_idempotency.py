"""Ticket 09: khóa idempotency của POST /requests theo từng người dùng + băm payload.

Từ ticket 10 POST trả 202 {request_id, job_id, status}; worker (backend.worker) gọi AI.

Chạy trên PostgreSQL thật; AI Engine (ranh giới HTTP ngoài) được thay bằng AI giả.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from backend import ai_contract, worker
from backend.ai_contract import optimization_horizon
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.tests.test_reoptimize import ai_answer
from backend.tests.test_tariff_book import add_cluster, add_station_with_port, add_tariffs


CLIENT = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


def add_user_with_vehicle(cursor, email, plate):
    cursor.execute(
        "INSERT INTO app_user (role, full_name, email) VALUES ('USER', 'Người dùng', %s) RETURNING user_id",
        (email,),
    )
    user_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO vehicle_model (brand, model_name, vehicle_type, connector_type, battery_kwh, max_kw) "
        "VALUES ('VinFast', 'VF 5 Plus', 'CAR', 'Type2', 37.23, 11) RETURNING model_id"
    )
    model_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO vehicle (user_id, model_id, plate_number) VALUES (%s, %s, %s) RETURNING vehicle_id",
        (user_id, model_id, plate),
    )
    return user_id, cursor.fetchone()[0]


@pytest.fixture
def booking_world(db_conn, monkeypatch):
    """Một cụm có biểu giá, một trạm Type2 và hai người dùng, mỗi người một xe."""
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, _port_id = add_station_with_port(cursor, cluster_id)
        alice = add_user_with_vehicle(cursor, "alice@sharegrid.vn", "43A-111.11")
        bob = add_user_with_vehicle(cursor, "bob@sharegrid.vn", "43A-222.22")
    db_conn.commit()
    ai_calls = []

    def fake_ai(snapshot):
        ai_calls.append(snapshot)
        return ai_answer(snapshot)

    monkeypatch.setattr(ai_contract, "_call_ai", fake_ai)
    return {"station_id": station_id, "alice": alice, "bob": bob, "ai_calls": ai_calls}


def payload(user, station_id, key, *, soc_target=80):
    user_id, vehicle_id = user
    slot0, _ = optimization_horizon()
    arrival = slot0 + timedelta(hours=1)
    return {
        "user_id": user_id,
        "vehicle_id": vehicle_id,
        "station_id": station_id,
        "arrival_time": arrival.isoformat(),
        "departure_time": (arrival + timedelta(hours=3)).isoformat(),
        "soc_now": 20,
        "soc_target": soc_target,
        "idempotency_key": key,
    }


def post_as(user, body):
    user_id, _ = user
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "Khách")
    return CLIENT.post("/api/v1/requests", json=body)


def my_request_ids(user):
    user_id, _ = user
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "Khách")
    return [row["request_id"] for row in CLIENT.get("/api/v1/requests/me").json()["data"]]


def test_replaying_the_same_booking_returns_the_first_response(booking_world):
    alice = booking_world["alice"]
    body = payload(alice, booking_world["station_id"], "form-1")

    first = post_as(alice, body)
    worker.run_until_idle("test-worker")
    again = post_as(alice, body)
    worker.run_until_idle("test-worker")

    assert first.status_code == 202, first.text
    assert again.status_code == 202, again.text
    assert again.json() == first.json()
    assert my_request_ids(alice) == [first.json()["request_id"]]
    assert len(booking_world["ai_calls"]) == 1  # gửi lại không xếp thêm job


def test_reusing_a_key_for_a_different_booking_is_rejected(booking_world):
    alice = booking_world["alice"]
    first = post_as(alice, payload(alice, booking_world["station_id"], "form-1"))

    other = post_as(alice, payload(alice, booking_world["station_id"], "form-1", soc_target=90))

    assert first.status_code == 202, first.text
    assert other.status_code == 422, other.text
    detail = other.json()["detail"]
    assert detail["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert detail["message"]
    assert my_request_ids(alice) == [first.json()["request_id"]]


def test_another_user_with_the_same_key_gets_an_independent_request(booking_world):
    alice, bob = booking_world["alice"], booking_world["bob"]
    station_id = booking_world["station_id"]

    mine = post_as(alice, payload(alice, station_id, "form-1"))
    theirs = post_as(bob, payload(bob, station_id, "form-1"))

    assert mine.status_code == 202, mine.text
    assert theirs.status_code == 202, theirs.text
    assert theirs.json()["request_id"] != mine.json()["request_id"]
    assert my_request_ids(alice) == [mine.json()["request_id"]]
    assert my_request_ids(bob) == [theirs.json()["request_id"]]


def test_retrying_after_the_ai_failed_reuses_the_pending_request_and_job(booking_world, monkeypatch):
    alice = booking_world["alice"]
    body = payload(alice, booking_world["station_id"], "form-1")

    def broken(snapshot):
        raise ai_contract.AIUpstreamError(503, "AI Engine is unavailable")

    monkeypatch.setattr(ai_contract, "_call_ai", broken)
    first = post_as(alice, body)
    worker.run_until_idle("test-worker")
    monkeypatch.setattr(ai_contract, "_call_ai", lambda snapshot: ai_answer(snapshot))
    retried = post_as(alice, body)

    assert first.status_code == 202, first.text
    assert retried.status_code == 202, retried.text
    assert retried.json() == first.json()
    assert my_request_ids(alice) == [retried.json()["request_id"]]
