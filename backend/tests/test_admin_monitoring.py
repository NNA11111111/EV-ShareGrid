"""Ticket 15 (EV-T10): giám sát hàng đợi/lượt tối ưu cho ADMIN và thông báo đổi lịch có diff.

Chạy trên PostgreSQL thật. AI Engine (ranh giới HTTP ngoài) được thay bằng AI giả qua
``backend.ai_contract._call_ai``; lượt tối ưu đi qua route + worker như khi chạy thật.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from ai_engine.schemas import OptimizeResponse
from backend import ai_contract, worker
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.tests.test_idempotency import add_user_with_vehicle
from backend.tests.test_job_worker import booking, failing_ai, post_booking
from backend.tests.test_reoptimize import ai_answer
from backend.tests.test_tariff_book import add_cluster, add_station_with_port, add_tariffs


CLIENT = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


def as_admin():
    app.dependency_overrides[get_current_user] = lambda: AuthUser(1, "ADMIN", "admin@sharegrid.vn", "Admin")


def answer(snapshot, *, solve_ms, status="OPTIMAL", algorithm="MILP_MPC", slots=()):
    body = ai_answer(snapshot, slots).model_dump(mode="json")
    return OptimizeResponse.model_validate({**body, "solve_ms": solve_ms, "status": status, "algorithm": algorithm})


@pytest.fixture
def world(db_conn):
    """Hai cụm có biểu giá, mỗi cụm một trạm Type2 7 kW; ba người dùng, mỗi người một xe."""
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        other_cluster = add_cluster(cursor, "Sơn Trà – Ven biển")
        add_tariffs(cursor, other_cluster)
        other_station, _ = add_station_with_port(cursor, other_cluster)
        alice = add_user_with_vehicle(cursor, "alice@sharegrid.vn", "43A-111.11")
        bob = add_user_with_vehicle(cursor, "bob@sharegrid.vn", "43A-222.22")
        carol = add_user_with_vehicle(cursor, "carol@sharegrid.vn", "43A-333.33")
    db_conn.commit()
    return {"cluster_id": cluster_id, "station_id": station_id, "port_id": port_id,
            "other_cluster": other_cluster, "other_station": other_station,
            "alice": alice, "bob": bob, "carol": carol}


def test_runs_report_each_optimization_round_as_the_solver_returned_it(world, monkeypatch):
    rounds = iter([
        {"solve_ms": 120, "status": "OPTIMAL", "algorithm": "MILP_MPC"},
        {"solve_ms": 340, "status": "FALLBACK", "algorithm": "LLF"},
    ])
    monkeypatch.setattr(ai_contract, "_call_ai", lambda snapshot: answer(snapshot, **next(rounds)))
    alice, bob = world["alice"], world["bob"]

    first = post_booking(alice, booking(alice, world["station_id"], "a-1")).json()
    worker.run_until_idle("test-worker")
    second = post_booking(bob, booking(bob, world["station_id"], "b-1")).json()
    worker.run_until_idle("test-worker")

    as_admin()
    response = CLIENT.get("/api/v1/admin/runs", params={"cluster_id": world["cluster_id"]})

    assert response.status_code == 200, response.text
    body = response.json()
    runs = body["runs"]  # mới nhất trước
    assert [
        (r["job_id"], r["algorithm"], r["status"], r["solve_ms"], r["n_requests"], r["fallback"], r["trigger_type"])
        for r in runs
    ] == [
        (second["job_id"], "LLF", "FALLBACK", 340, 2, True, "NEW_BOOKING"),
        (first["job_id"], "MILP_MPC", "OPTIMAL", 120, 1, False, "NEW_BOOKING"),
    ]
    assert runs[0]["cluster_id"] == world["cluster_id"]
    assert runs[0]["version"] > runs[1]["version"] >= 1
    assert runs[0]["started_at"].endswith("+07:00")
    assert body["summary"] == {
        "total_runs": 2,
        "fallback_count": 1,
        "avg_solve_ms": 230.0,
        "max_solve_ms": 340,
        "by_status": {"FALLBACK": 1, "OPTIMAL": 1},
    }


def test_a_fallback_run_keeps_the_reason_the_solver_gave_and_explains_it_to_the_user(world, monkeypatch):
    def fallback(snapshot):
        body = answer(snapshot, solve_ms=900, status="FALLBACK", algorithm="LLF").model_dump(mode="json")
        return OptimizeResponse.model_validate({**body, "fallback_reason": "TIME_BUDGET_EXHAUSTED"})

    monkeypatch.setattr(ai_contract, "_call_ai", fallback)
    alice = world["alice"]
    created = post_booking(alice, booking(alice, world["station_id"], "a-fallback")).json()
    worker.run_until_idle("test-worker")

    as_admin()
    [run] = CLIENT.get("/api/v1/admin/runs", params={"cluster_id": world["cluster_id"]}).json()["runs"]
    app.dependency_overrides[get_current_user] = lambda: AuthUser(alice[0], "USER", "alice@sharegrid.vn", "Alice")
    schedule = CLIENT.get(f"/api/v1/requests/{created['request_id']}/schedule").json()

    assert (run["status"], run["algorithm"], run["fallback"], run["fallback_reason"]) == (
        "FALLBACK", "LLF", True, "TIME_BUDGET_EXHAUSTED",
    )
    assert schedule["solver_status"] == "FALLBACK"
    assert schedule["explanation"].startswith("AI giả trong test.")
    assert "Lịch dự phòng (LLF): bộ giải chính hết thời gian cho phép" in schedule["explanation"]


def test_an_optimal_run_has_no_fallback_reason(world, monkeypatch):
    monkeypatch.setattr(ai_contract, "_call_ai", lambda snapshot: answer(snapshot, solve_ms=5))
    alice = world["alice"]
    post_booking(alice, booking(alice, world["station_id"], "a-optimal"))
    worker.run_until_idle("test-worker")

    as_admin()
    [run] = CLIENT.get("/api/v1/admin/runs", params={"cluster_id": world["cluster_id"]}).json()["runs"]

    assert (run["status"], run["fallback_reason"]) == ("OPTIMAL", None)


def test_monitoring_is_for_admins_only(world):
    app.dependency_overrides[get_current_user] = lambda: AuthUser(2, "USER", "u@sharegrid.vn", "Khách")

    assert CLIENT.get("/api/v1/admin/runs").status_code == 403
    assert CLIENT.get("/api/v1/admin/jobs").status_code == 403


def queue_of(body, cluster_id):
    return next(item for item in body["queue"] if item["cluster_id"] == cluster_id)


def test_jobs_show_queue_depth_per_cluster_running_and_failed_jobs(world, monkeypatch):
    from backend import jobs

    monkeypatch.setattr(jobs, "RETRY_BASE_SECONDS", 60.0)
    alice, bob, carol = world["alice"], world["bob"], world["carol"]
    # Cụm 2: lượt tối ưu lỗi AI, đang chờ thử lại.
    monkeypatch.setattr(ai_contract, "_call_ai", failing_ai)
    failed = post_booking(carol, booking(carol, world["other_station"], "c-1")).json()
    assert worker.run_once("test-worker") is True
    # Cụm 1: hai booking gộp vào một job đang chờ.
    queued = post_booking(alice, booking(alice, world["station_id"], "a-1")).json()
    post_booking(bob, booking(bob, world["station_id"], "b-1"))

    as_admin()
    response = CLIENT.get("/api/v1/admin/jobs")

    assert response.status_code == 200, response.text
    body = response.json()
    main = queue_of(body, world["cluster_id"])
    assert (main["queued_jobs"], main["running_jobs"], main["failed_jobs"]) == (1, 0, 0)
    assert (main["pending_events"], main["retrying_events"], main["dead_events"], main["queue_depth"]) == (2, 0, 0, 2)
    assert main["oldest_pending_at"].endswith("+07:00")
    other = queue_of(body, world["other_cluster"])
    assert (other["queued_jobs"], other["running_jobs"], other["failed_jobs"]) == (0, 0, 1)
    assert (other["pending_events"], other["retrying_events"], other["queue_depth"]) == (0, 1, 1)
    assert body["totals"]["queue_depth"] == 3

    by_id = {job["job_id"]: job for job in body["jobs"]}
    waiting = by_id[queued["job_id"]]
    assert (waiting["status"], waiting["events_count"], waiting["request_count"]) == ("QUEUED", 2, 2)
    broken = by_id[failed["job_id"]]
    assert broken["status"] == "FAILED"
    assert broken["error"]["code"] == "AI_UNAVAILABLE"
    assert broken["retry_at"] is not None

    claimed = jobs.claim_job("busy-worker")  # một worker nhận job cụm 1 và đang giải
    assert claimed.job_id == queued["job_id"]
    body = CLIENT.get("/api/v1/admin/jobs", params={"cluster_id": world["cluster_id"]}).json()
    main = queue_of(body, world["cluster_id"])
    assert (main["queued_jobs"], main["running_jobs"], main["queue_depth"]) == (0, 1, 2)
    assert [(job["job_id"], job["status"], job["worker_id"]) for job in body["jobs"]] == [
        (queued["job_id"], "RUNNING", "busy-worker"),
    ]
    assert body["jobs"][0]["lease_expired"] is False
    assert [item["cluster_id"] for item in body["queue"]] == [world["cluster_id"]]


def test_events_that_ran_out_of_retries_are_counted_as_dead_outside_the_queue_depth(world, monkeypatch):
    from backend import jobs

    monkeypatch.setattr(jobs, "RETRY_BASE_SECONDS", 0.0)
    monkeypatch.setattr(jobs, "MAX_EVENT_ATTEMPTS", 1)
    monkeypatch.setattr(ai_contract, "_call_ai", failing_ai)
    carol = world["carol"]
    post_booking(carol, booking(carol, world["other_station"], "c-dead"))
    assert worker.run_once("test-worker") is True  # lần thử duy nhất lỗi → event DEAD

    as_admin()
    body = CLIENT.get("/api/v1/admin/jobs").json()

    other = queue_of(body, world["other_cluster"])
    assert (other["dead_events"], other["retrying_events"], other["queue_depth"]) == (1, 0, 0)
    assert body["totals"]["dead_events"] == 1


def test_finished_rounds_leave_the_queue_empty(world, monkeypatch):
    monkeypatch.setattr(ai_contract, "_call_ai", lambda snapshot: answer(snapshot, solve_ms=5))
    alice = world["alice"]
    done = post_booking(alice, booking(alice, world["station_id"], "a-1")).json()
    worker.run_until_idle("test-worker")

    as_admin()
    body = CLIENT.get("/api/v1/admin/jobs", params={"cluster_id": world["cluster_id"]}).json()

    main = queue_of(body, world["cluster_id"])
    assert (main["queued_jobs"], main["running_jobs"], main["failed_jobs"], main["queue_depth"]) == (0, 0, 0, 0)
    assert main["oldest_pending_at"] is None
    job = body["jobs"][0]
    assert (job["job_id"], job["status"], job["error"], job["retry_at"]) == (done["job_id"], "COMPLETED", None, None)
    assert job["version"] >= 1
    assert job["finished_at"].endswith("+07:00")


def notifications_of(user_id):
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "Khách")
    response = CLIENT.get("/api/v1/notifications")
    assert response.status_code == 200, response.text
    return response.json()["notifications"]


def test_schedule_change_notification_carries_version_old_and_new_port_and_time_and_reason(
    world, db_conn, monkeypatch
):
    """P1 báo hỏng: lịch của Alice dời từ P1 sang P2 và lùi 1 giờ; thông báo nói rõ cũ → mới."""
    from backend import jobs
    from backend.ai_contract import optimization_horizon

    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO port (station_id, port_code, connector_type, control_type, min_power_kw, "
            "max_power_kw) VALUES (%s, 'P2', 'Type2', 'CONTINUOUS', 0, 7) RETURNING port_id",
            (world["station_id"],),
        )
        p2 = cursor.fetchone()[0]
    db_conn.commit()
    p1 = world["port_id"]
    slot0, _ = optimization_horizon()
    first_start, moved_start = slot0 + timedelta(hours=1), slot0 + timedelta(hours=2)
    plan = {}

    def ai(snapshot):
        (request,) = snapshot["requests"]
        port, start = plan["slots"]
        slots = [(request["request_id"], port, start + timedelta(minutes=15 * i), 7) for i in range(2)]
        return answer(snapshot, solve_ms=10, slots=slots)

    monkeypatch.setattr(ai_contract, "_call_ai", ai)
    alice = world["alice"]
    plan["slots"] = (p1, first_start)
    booked = post_booking(alice, booking(alice, world["station_id"], "a-1")).json()
    worker.run_until_idle("test-worker")
    assert notifications_of(alice[0]) == []  # request mới của chính mình: không báo "đổi lịch"

    with db_conn.cursor() as cursor:  # HOST báo P1 hỏng → backend xếp tối ưu lại cụm
        cursor.execute("UPDATE port SET status = 'MAINTENANCE' WHERE port_id = %s", (p1,))
        fault_job = jobs.enqueue_optimization(cursor, world["cluster_id"], "PORT_FAULT")
    db_conn.commit()
    plan["slots"] = (p2, moved_start)
    worker.run_until_idle("test-worker")

    as_admin()
    versions = [run["version"] for run in CLIENT.get(
        "/api/v1/admin/runs", params={"cluster_id": world["cluster_id"]}).json()["runs"]]
    (notice,) = notifications_of(alice[0])
    assert notice["type"] == "SCHEDULE_CHANGED"
    assert notice["request_id"] == booked["request_id"]
    diff = notice["payload"]
    assert diff["version"] == versions[0]
    assert diff["previous_version"] == versions[1]
    assert diff["job_id"] == fault_job
    assert diff["reason"]["codes"] == ["PORT_FAULT"]
    assert "bảo trì" in diff["reason"]["message"]
    assert diff["old"]["segments"] == [{
        "port_id": p1, "port_code": "P1", "slots": 2,
        "start": first_start.isoformat(), "end": (first_start + timedelta(minutes=30)).isoformat(),
    }]
    assert diff["new"]["segments"] == [{
        "port_id": p2, "port_code": "P2", "slots": 2,
        "start": moved_start.isoformat(), "end": (moved_start + timedelta(minutes=30)).isoformat(),
    }]
    assert diff["shortfall_kwh"] == {"old": 0.0, "new": 0.0}
    hhmm = lambda value: value.strftime("%H:%M")  # noqa: E731
    assert f"phiên bản {versions[0]}" in notice["body"]
    assert f"cổng P1 {hhmm(first_start)}–{hhmm(first_start + timedelta(minutes=30))}" in notice["body"]
    assert f"cổng P2 {hhmm(moved_start)}–{hhmm(moved_start + timedelta(minutes=30))}" in notice["body"]
    assert "bảo trì" in notice["body"]


def test_notice_for_a_request_that_lost_its_slots_reports_the_new_shortfall_and_every_reason():
    from datetime import datetime
    from decimal import Decimal

    from backend.schedule_diff import schedule_change_notice
    from backend.tariff_book import VN_TZ

    start = datetime(2026, 12, 10, 17, 0, tzinfo=VN_TZ)
    title, body, payload = schedule_change_notice(
        version=9, previous_version=8, run_id=4, job_id=3, cluster_id=1,
        trigger_codes=["NEW_BOOKING", "GRID_LIMIT_CHANGED", "NEW_BOOKING"],
        old_slots=[(5, start), (5, start + timedelta(minutes=15)), (6, start + timedelta(minutes=45))],
        new_slots=[],
        port_codes={5: "P1", 6: "P2"},
        old_shortfall_kwh=Decimal("0"), new_shortfall_kwh=Decimal("0.2"),
        tz=VN_TZ,
    )

    assert title == "Lịch sạc đã thay đổi"
    assert body == (
        "Lịch sạc đã chuyển sang phiên bản 9. "
        "Trước: cổng P1 17:00–17:30 (10/12), cổng P2 17:45–18:00 (10/12). Sau: không còn slot sạc. "
        "Điện còn thiếu: 0 → 0,2 kWh. "
        "Lý do: có yêu cầu sạc mới trong cụm; trần công suất của cụm thay đổi."
    )
    assert payload["reason"]["codes"] == ["NEW_BOOKING", "GRID_LIMIT_CHANGED"]
    assert payload["old"]["port_codes"] == ["P1", "P2"]
    assert payload["old"]["start"] == "2026-12-10T17:00:00+07:00"
    assert payload["old"]["end"] == "2026-12-10T18:00:00+07:00"
    assert payload["new"] == {"segments": [], "port_codes": [], "start": None, "end": None}
    assert payload["shortfall_kwh"] == {"old": 0.0, "new": 0.2}
