"""Ticket 10 (EV-T07c): hàng đợi optimization_job trên PostgreSQL + worker.

Chạy trên PostgreSQL thật; AI Engine (ranh giới HTTP ngoài) được thay bằng AI giả qua
``backend.ai_contract._call_ai``. Worker được gọi qua interface công khai
``backend.worker.run_once`` / ``run_until_idle``.
"""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from backend import ai_contract, worker
from backend.ai_contract import AIUpstreamError, optimization_horizon
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.tests.test_idempotency import add_user_with_vehicle
from backend.tests.test_reoptimize import ai_answer
from backend.tests.test_tariff_book import add_cluster, add_station_with_port, add_tariffs


CLIENT = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def world(db_conn, monkeypatch):
    """Một cụm có biểu giá, một trạm Type2 7 kW và hai người dùng, mỗi người một xe."""
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        alice = add_user_with_vehicle(cursor, "alice@sharegrid.vn", "43A-111.11")
        bob = add_user_with_vehicle(cursor, "bob@sharegrid.vn", "43A-222.22")
    db_conn.commit()
    ai_calls = []

    def fake_ai(snapshot):
        ai_calls.append({"snapshot": snapshot, "thread": threading.current_thread().name})
        return ai_answer(snapshot)

    monkeypatch.setattr(ai_contract, "_call_ai", fake_ai)
    return {"cluster_id": cluster_id, "station_id": station_id, "port_id": port_id,
            "alice": alice, "bob": bob, "ai_calls": ai_calls}


def as_user(user):
    user_id, _ = user
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "Khách")


def booking(user, station_id, key, *, start_offset=timedelta(hours=1)):
    user_id, vehicle_id = user
    slot0, _ = optimization_horizon()
    arrival = slot0 + start_offset
    return {
        "user_id": user_id,
        "vehicle_id": vehicle_id,
        "station_id": station_id,
        "arrival_time": arrival.isoformat(),
        "departure_time": (arrival + timedelta(hours=3)).isoformat(),
        "soc_now": 20,
        "soc_target": 80,
        "idempotency_key": key,
    }


def post_booking(user, body):
    as_user(user)
    return CLIENT.post("/api/v1/requests", json=body)


def get_job(user, job_id):
    as_user(user)
    return CLIENT.get(f"/api/v1/jobs/{job_id}")


def request_status(db_conn, request_id):
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT status FROM charging_request WHERE request_id = %s", (request_id,))
        status = cursor.fetchone()[0]
    db_conn.commit()
    return status


def test_booking_is_acknowledged_with_202_and_scheduled_by_the_worker(world, db_conn):
    alice = world["alice"]

    response = post_booking(alice, booking(alice, world["station_id"], "form-1"))

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "QUEUED"
    assert isinstance(body["request_id"], int) and isinstance(body["job_id"], int)
    assert world["ai_calls"] == []  # POST không gọi AI
    queued = get_job(alice, body["job_id"])
    assert queued.status_code == 200, queued.text
    assert queued.json()["status"] == "QUEUED"
    assert queued.json()["request_id"] == body["request_id"]

    worker.run_until_idle("test-worker")

    done = get_job(alice, body["job_id"]).json()
    assert done["status"] == "COMPLETED"
    assert done["version"] >= 1
    assert done["requests"] == [{"request_id": body["request_id"], "status": "SCHEDULED"}]
    assert request_status(db_conn, body["request_id"]) == "SCHEDULED"
    assert len(world["ai_calls"]) == 1


def outbox_statuses(db_conn):
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT status, COUNT(*) FROM outbox_event GROUP BY status")
        rows = dict(cursor.fetchall())
    db_conn.commit()
    return rows


def failing_ai(snapshot):
    raise AIUpstreamError(503, "AI Engine is unavailable")


def test_bookings_waiting_in_the_same_cluster_share_one_job_and_one_solve(world, db_conn):
    alice, bob = world["alice"], world["bob"]

    mine = post_booking(alice, booking(alice, world["station_id"], "a-1")).json()
    theirs = post_booking(bob, booking(bob, world["station_id"], "b-1")).json()

    assert mine["job_id"] == theirs["job_id"]
    assert worker.run_until_idle("test-worker") == 1
    assert len(world["ai_calls"]) == 1
    assert {r["request_id"] for r in world["ai_calls"][0]["snapshot"]["requests"]} == {
        str(mine["request_id"]), str(theirs["request_id"]),
    }
    # Mỗi người chỉ thấy request của mình trong job chung.
    assert get_job(alice, mine["job_id"]).json()["requests"] == [
        {"request_id": mine["request_id"], "status": "SCHEDULED"}
    ]
    assert get_job(bob, theirs["job_id"]).json()["request_id"] == theirs["request_id"]
    assert outbox_statuses(db_conn) == {"PUBLISHED": 2}


def test_a_user_cannot_read_a_job_holding_only_other_users_requests(world):
    alice, bob = world["alice"], world["bob"]
    mine = post_booking(alice, booking(alice, world["station_id"], "a-1")).json()
    worker.run_until_idle("test-worker")
    theirs = post_booking(bob, booking(bob, world["station_id"], "b-1")).json()

    assert theirs["job_id"] != mine["job_id"]  # job đầu đã chạy xong: request sau vào job mới
    response = get_job(alice, theirs["job_id"])
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "JOB_NOT_FOUND"
    assert get_job(alice, 999_999).status_code == 404


def test_failed_solve_is_retried_from_the_outbox_and_the_job_follows_to_completion(
    world, db_conn, monkeypatch
):
    from backend import jobs

    monkeypatch.setattr(jobs, "RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(ai_contract, "_call_ai", failing_ai)
    alice = world["alice"]
    body = post_booking(alice, booking(alice, world["station_id"], "a-1")).json()

    assert worker.run_once("test-worker") is True
    failed = get_job(alice, body["job_id"]).json()
    assert failed["status"] == "FAILED"
    assert failed["error"]["code"] == "AI_UNAVAILABLE"
    assert failed["error"]["message"]
    assert failed["retry_at"] is not None
    assert request_status(db_conn, body["request_id"]) == "PENDING"

    monkeypatch.setattr(ai_contract, "_call_ai", lambda snapshot: ai_answer(snapshot))
    worker.run_until_idle("test-worker")

    done = get_job(alice, body["job_id"]).json()
    assert done["status"] == "COMPLETED"
    assert done["current_job_id"] != body["job_id"]
    assert request_status(db_conn, body["request_id"]) == "SCHEDULED"
    assert outbox_statuses(db_conn) == {"PUBLISHED": 1}


def test_failed_event_waits_for_its_backoff_before_the_next_attempt(world, db_conn, monkeypatch):
    from backend import jobs

    monkeypatch.setattr(jobs, "RETRY_BASE_SECONDS", 60.0)
    monkeypatch.setattr(ai_contract, "_call_ai", failing_ai)
    alice = world["alice"]
    post_booking(alice, booking(alice, world["station_id"], "a-1"))

    assert worker.run_once("test-worker") is True
    assert worker.run_once("test-worker") is False  # chưa tới hạn thử lại
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT status, attempts, EXTRACT(EPOCH FROM next_attempt_at - clock_timestamp()) FROM outbox_event"
        )
        status, attempts, wait_seconds = cursor.fetchone()
    db_conn.commit()
    assert (status, attempts) == ("FAILED", 1)
    assert 50 < float(wait_seconds) <= 60


def test_event_that_keeps_failing_ends_dead_and_the_job_reports_why(world, db_conn, monkeypatch):
    from backend import jobs

    monkeypatch.setattr(jobs, "RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(jobs, "MAX_EVENT_ATTEMPTS", 3)
    monkeypatch.setattr(ai_contract, "_call_ai", failing_ai)
    alice = world["alice"]
    body = post_booking(alice, booking(alice, world["station_id"], "a-1")).json()

    assert worker.run_until_idle("test-worker") == 3

    final = get_job(alice, body["job_id"]).json()
    assert final["status"] == "FAILED"
    assert final["retry_at"] is None
    assert final["error"]["code"] == "AI_UNAVAILABLE"
    assert outbox_statuses(db_conn) == {"DEAD": 1}


def test_job_of_a_dead_worker_is_reclaimed_after_its_lease_and_the_dead_worker_is_fenced(
    world, db_conn
):
    import time

    from backend import jobs
    from backend.reoptimize import reoptimize_cluster

    alice = world["alice"]
    body = post_booking(alice, booking(alice, world["station_id"], "a-1")).json()
    dead = jobs.claim_job("dead-worker", lease_seconds=0.3)  # claim rồi "chết"
    assert dead is not None and dead.job_id == body["job_id"]
    assert worker.run_once("live-worker") is False  # lease còn hạn: chưa ai nhận lại

    time.sleep(0.5)
    assert worker.run_once("live-worker") is True

    done = get_job(alice, body["job_id"]).json()
    assert done["status"] == "COMPLETED"
    assert done["current_job_id"] == body["job_id"]
    late = reoptimize_cluster(world["cluster_id"], lease=dead.lease)
    assert late.status == "FAILED" and late.code == "LEASE_LOST"
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM optimization_run")
        assert cursor.fetchone()[0] == 1
    db_conn.commit()


def concurrently(calls):
    """Chạy các hàm cùng lúc (mỗi hàm một thread, xuất phát cùng một barrier); trả kết quả theo thứ tự."""
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def run(index, call):
        barrier.wait(10)
        results[index] = call()

    threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    return results


def test_twenty_concurrent_bookings_in_one_cluster_are_acked_coalesced_and_all_scheduled(
    world, db_conn, monkeypatch
):
    users = [world["alice"], world["bob"]]
    with db_conn.cursor() as cursor:
        for index in range(18):
            users.append(add_user_with_vehicle(cursor, f"user{index}@sharegrid.vn", f"43A-300.{index:02d}"))
    db_conn.commit()

    # Nhiều người dùng cùng lúc: người gọi lấy từ header của test (dependency_overrides dùng chung).
    def current_user(request: Request):
        return AuthUser(int(request.headers["X-Test-User"]), "USER", "u@sharegrid.vn", "Khách")

    app.dependency_overrides[get_current_user] = current_user
    stop = threading.Event()

    def background_worker():
        while not stop.is_set():
            if not worker.run_once("worker-thread"):
                stop.wait(0.05)

    runner = threading.Thread(target=background_worker, name="worker-thread")
    runner.start()
    try:
        responses = concurrently([
            lambda user=user, i=i: TestClient(app).post(
                "/api/v1/requests",
                json=booking(user, world["station_id"], f"burst-{i}"),
                headers={"X-Test-User": str(user[0])},
            )
            for i, user in enumerate(users)
        ])
    finally:
        stop.set()
        runner.join(30)
    worker.run_until_idle("drain")

    assert [r.status_code for r in responses] == [202] * 20, [r.text for r in responses if r.status_code != 202]
    bodies = [r.json() for r in responses]
    request_ids = [body["request_id"] for body in bodies]
    assert len(set(request_ids)) == 20  # 0 request trùng
    batches = {body["job_id"] for body in bodies}
    # POST không bao giờ gọi AI; số lượt giải ≤ số đợt gộp.
    assert {call["thread"] for call in world["ai_calls"]} <= {"worker-thread", "MainThread"}
    assert 1 <= len(world["ai_calls"]) <= len(batches)
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT request_id, status FROM charging_request ORDER BY request_id")
        statuses = dict(cursor.fetchall())
        cursor.execute("SELECT status, COUNT(*) FROM optimization_job GROUP BY status")
        job_statuses = dict(cursor.fetchall())
        # 0 kết quả stale: mỗi run đã ghi một version riêng, và lịch hiện hành của mọi request
        # đến từ run có version lớn nhất.
        cursor.execute("SELECT run_id, input_json->>'input_version' FROM optimization_run ORDER BY run_id")
        runs = cursor.fetchall()
        cursor.execute(
            """
            SELECT DISTINCT ON (request_id) request_id, run_id FROM run_request
            ORDER BY request_id, run_id DESC
            """
        )
        latest_run = dict(cursor.fetchall())
    db_conn.commit()
    assert set(statuses) == set(request_ids)
    assert set(statuses.values()) == {"SCHEDULED"}
    assert set(job_statuses) <= {"COMPLETED", "SUPERSEDED"}
    versions = [int(version) for _, version in runs]
    assert versions == sorted(set(versions))
    assert set(latest_run.values()) == {runs[-1][0]}
    for user, body in zip(users, bodies):
        job = TestClient(app).get(f"/api/v1/jobs/{body['job_id']}", headers={"X-Test-User": str(user[0])})
        assert job.json()["status"] == "COMPLETED", job.text
    assert outbox_statuses(db_conn) == {"PUBLISHED": 20}


def test_two_simultaneous_posts_with_the_same_key_create_one_request(world, db_conn):
    alice = world["alice"]
    as_user(alice)
    body = booking(alice, world["station_id"], "double-click")

    first, second = concurrently([
        lambda: TestClient(app).post("/api/v1/requests", json=body),
        lambda: TestClient(app).post("/api/v1/requests", json=body),
    ])

    assert (first.status_code, second.status_code) == (202, 202), (first.text, second.text)
    assert first.json() == second.json()
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM charging_request")
        assert cursor.fetchone()[0] == 1
    db_conn.commit()


def test_late_replay_outside_the_horizon_returns_the_original_request_and_job(world, db_conn, monkeypatch):
    from backend.routes import requests as requests_route

    alice = world["alice"]
    body = booking(alice, world["station_id"], "a-1")
    first = post_booking(alice, body)
    worker.run_until_idle("test-worker")
    # Giờ đã trôi: khung đặt ban đầu nằm trước horizon mới.
    start, end = optimization_horizon()
    monkeypatch.setattr(
        requests_route, "optimization_horizon", lambda: (start + timedelta(days=1), end + timedelta(days=1))
    )

    replay = post_booking(alice, body)
    fresh = post_booking(alice, booking(alice, world["station_id"], "a-2", start_offset=timedelta(hours=5)))

    assert first.status_code == 202, first.text
    assert replay.status_code == 202, replay.text
    assert replay.json() == first.json()
    assert fresh.status_code == 422  # yêu cầu mới vẫn bị kiểm horizon, đồng bộ, không xếp job
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM charging_request")
        assert cursor.fetchone()[0] == 1
        cursor.execute("SELECT COUNT(*) FROM optimization_job")
        assert cursor.fetchone()[0] == 1
    db_conn.commit()


def _insert_pending_event(db_conn, cluster_id, age):
    with db_conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO outbox_event (cluster_id, aggregate_type, aggregate_id, event_type, payload_json, created_at)
            VALUES (%s, 'GRID_CLUSTER', %s, 'NEW_BOOKING', '{}'::jsonb, clock_timestamp() - %s)
            RETURNING event_id
            """,
            (cluster_id, cluster_id, age),
        )
        event_id = cursor.fetchone()[0]
    db_conn.commit()
    return event_id


def _event_status(db_conn, event_id):
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT status FROM outbox_event WHERE event_id = %s", (event_id,))
        status = cursor.fetchone()[0]
    db_conn.commit()
    return status


def test_orphan_pending_event_without_a_job_is_picked_up_and_published(world, db_conn):
    orphan = _insert_pending_event(db_conn, world["cluster_id"], timedelta(days=25))

    worker.run_until_idle("test-worker")

    assert _event_status(db_conn, orphan) == "PUBLISHED"
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT status FROM optimization_job WHERE %s = ANY(event_ids)", (orphan,))
        assert [row[0] for row in cursor.fetchall()] == ["COMPLETED"]
    db_conn.commit()


def test_fresh_pending_event_is_left_for_the_route_that_created_it(world, db_conn):
    fresh = _insert_pending_event(db_conn, world["cluster_id"], timedelta(seconds=5))

    worker.run_until_idle("test-worker")

    assert _event_status(db_conn, fresh) == "PENDING"
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM optimization_job")
        assert cursor.fetchone()[0] == 0
    db_conn.commit()
