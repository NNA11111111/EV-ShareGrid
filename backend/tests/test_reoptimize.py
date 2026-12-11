"""Ticket 08: module tối ưu lại cụm (backend.reoptimize) trên PostgreSQL thật.

AI Engine (ranh giới HTTP ngoài) được thay bằng AI giả qua ``backend.ai_contract._call_ai``.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from backend import ai_contract
from backend.ai_contract import AIUpstreamError, OptimizeResponse, optimization_horizon
from backend.db import close_pool
from backend.tests.test_tariff_book import add_cluster, add_request, add_station_with_port, add_tariffs


TZ = ZoneInfo("Asia/Ho_Chi_Minh")


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()


def ai_answer(snapshot, slots=()):
    """Phản hồi AI hợp lệ cho mọi request trong snapshot; ``slots`` = [(request_id, port_id, slot_start, kW)]."""
    results = [
        {
            "request_id": str(request["request_id"]),
            "allocated_kwh": 0,
            "shortfall_kwh": 0,
            "expected_soc": 80,
            "estimated_cost_vnd": 0,
            "explanation": "AI giả trong test.",
        }
        for request in snapshot["requests"]
    ]
    return OptimizeResponse.model_validate({
        "status": "OPTIMAL",
        "algorithm": "MILP_MPC",
        "solve_ms": 1,
        "kpi": {"total_shortfall_kwh": 0, "total_cost_vnd": 0, "peak_power_kw": 0,
                "on_time_rate": 1, "cap_violations": 0},
        "request_results": results,
        "schedules": [
            {"request_id": str(rid), "port_id": str(pid), "slot_start": start.isoformat(), "power_kw": kw}
            for rid, pid, start, kw in slots
        ],
    })


@pytest.fixture
def cluster(db_conn):
    """Cụm có biểu giá, một trạm 1 cổng 7 kW và một request PENDING đến từ đầu slot hiện tại."""
    slot0, _ = optimization_horizon()
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=slot0, departure=slot0 + timedelta(hours=3),
            energy_kwh=3, status="PENDING",
        )
    db_conn.commit()
    return {"cluster_id": cluster_id, "station_id": station_id, "port_id": port_id,
            "user_id": user_id, "request_id": request_id, "slot0": slot0}


def active_slots(db_conn, request_id):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT slot_start, version FROM schedule WHERE request_id = %s AND is_active ORDER BY slot_start",
            (request_id,),
        )
        rows = [(row[0].astimezone(TZ), row[1]) for row in cursor.fetchall()]
    db_conn.commit()
    return rows


def count_runs(db_conn, cluster_id):
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM optimization_run WHERE cluster_id = %s", (cluster_id,))
        count = cursor.fetchone()[0]
    db_conn.commit()
    return count


def test_no_advisory_lock_is_held_while_the_ai_is_solving(db_conn, cluster, monkeypatch):
    from backend.reoptimize import reoptimize_cluster

    seen_locks = []

    def slow_ai(snapshot):
        with db_conn.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM pg_locks WHERE locktype = 'advisory'")
            seen_locks.append(cursor.fetchone()[0])
        db_conn.commit()
        return ai_answer(snapshot)

    monkeypatch.setattr(ai_contract, "_call_ai", slow_ai)

    outcome = reoptimize_cluster(cluster["cluster_id"], trigger_type="NEW_BOOKING")

    assert outcome.status == "COMPLETED", outcome
    assert seen_locks == [0]


def test_overlapping_runs_commit_only_the_newer_result(db_conn, cluster, monkeypatch):
    """A gọi AI chậm; B chạy trọn trong lúc đó. Kết quả cũ của A không được ghi."""
    from backend.reoptimize import reoptimize_cluster

    entered, release = threading.Event(), threading.Event()
    calls = []
    slot0, rid, pid = cluster["slot0"], cluster["request_id"], cluster["port_id"]

    def ai(snapshot):
        calls.append(snapshot["input_version"])
        if len(calls) == 1:  # lượt A: dừng giữa lúc giải
            entered.set()
            release.wait(5)
            return ai_answer(snapshot, [(rid, pid, slot0 + timedelta(hours=2), 7)])
        return ai_answer(snapshot, [(rid, pid, slot0 + timedelta(hours=1), 7)])

    monkeypatch.setattr(ai_contract, "_call_ai", ai)
    outcomes = {}
    first = threading.Thread(
        target=lambda: outcomes.__setitem__("A", reoptimize_cluster(cluster["cluster_id"], trigger_type="NEW_BOOKING"))
    )
    first.start()
    assert entered.wait(5)
    outcomes["B"] = reoptimize_cluster(cluster["cluster_id"], trigger_type="USER_CANCEL")
    release.set()
    first.join(10)

    assert outcomes["B"].status == "COMPLETED"
    assert outcomes["A"].status == "SUPERSEDED"
    assert count_runs(db_conn, cluster["cluster_id"]) == 1
    assert active_slots(db_conn, rid) == [(slot0 + timedelta(hours=1), outcomes["B"].input_version)]
    assert outcomes["B"].input_version > outcomes["A"].input_version


def test_a_stale_result_is_solved_again_when_the_newer_run_failed(db_conn, cluster, monkeypatch):
    from backend.reoptimize import reoptimize_cluster

    entered, release = threading.Event(), threading.Event()
    calls = []
    slot0, rid, pid = cluster["slot0"], cluster["request_id"], cluster["port_id"]

    def ai(snapshot):
        calls.append(snapshot["input_version"])
        if len(calls) == 1:
            entered.set()
            release.wait(5)
        elif len(calls) == 2:  # lượt B: AI lỗi
            raise AIUpstreamError(503, "AI Engine is unavailable")
        return ai_answer(snapshot, [(rid, pid, slot0 + timedelta(hours=1), 7)])

    monkeypatch.setattr(ai_contract, "_call_ai", ai)
    outcomes = {}
    first = threading.Thread(
        target=lambda: outcomes.__setitem__("A", reoptimize_cluster(cluster["cluster_id"], trigger_type="NEW_BOOKING"))
    )
    first.start()
    assert entered.wait(5)
    outcomes["B"] = reoptimize_cluster(cluster["cluster_id"], trigger_type="PORT_FAULT")
    release.set()
    first.join(10)

    assert outcomes["B"].status == "FAILED"
    assert outcomes["A"].status == "COMPLETED"
    assert outcomes["A"].attempts == 2
    assert len(calls) == 3 and calls[2] > calls[1] > calls[0]
    assert count_runs(db_conn, cluster["cluster_id"]) == 1
    assert active_slots(db_conn, rid) == [(slot0 + timedelta(hours=1), calls[2])]


def test_energy_the_ai_puts_in_slot_zero_is_saved(db_conn, cluster, monkeypatch):
    from backend.reoptimize import reoptimize_cluster

    slot0, rid, pid = cluster["slot0"], cluster["request_id"], cluster["port_id"]
    monkeypatch.setattr(ai_contract, "_call_ai", lambda snapshot: ai_answer(snapshot, [(rid, pid, slot0, 7)]))

    outcome = reoptimize_cluster(
        cluster["cluster_id"], trigger_type="NEW_BOOKING", snapshot_time=slot0 + timedelta(minutes=7),
    )

    assert outcome.status == "COMPLETED", outcome
    assert [start for start, _ in active_slots(db_conn, rid)] == [slot0]


def test_the_running_slot_is_sent_as_previous_schedule_and_kept(db_conn, cluster, monkeypatch):
    from backend.reoptimize import reoptimize_cluster

    slot0, rid, pid = cluster["slot0"], cluster["request_id"], cluster["port_id"]
    snapshots = []

    def ai(snapshot):
        snapshots.append(snapshot)
        frozen = [(row["request_id"], row["port_id"], datetime.fromisoformat(row["slot_start"]), row["power_kw"])
                  for row in snapshot["previous_schedule"]]
        return ai_answer(snapshot, frozen or [(rid, pid, slot0, 7)])

    monkeypatch.setattr(ai_contract, "_call_ai", ai)

    reoptimize_cluster(cluster["cluster_id"], trigger_type="NEW_BOOKING", snapshot_time=slot0 + timedelta(minutes=2))
    second = reoptimize_cluster(cluster["cluster_id"], trigger_type="USER_CANCEL", snapshot_time=slot0 + timedelta(minutes=9))

    assert second.status == "COMPLETED", second
    assert [(row["slot_start"], row["power_kw"]) for row in snapshots[1]["previous_schedule"]] == [
        (slot0.isoformat(), 7.0)
    ]
    assert active_slots(db_conn, rid) == [(slot0, second.input_version)]


def test_ai_failure_is_reported_as_an_outcome_not_raised(db_conn, cluster, monkeypatch):
    from backend.reoptimize import reoptimize_cluster

    def broken(snapshot):
        raise AIUpstreamError(503, "AI Engine timed out after 15 seconds")

    monkeypatch.setattr(ai_contract, "_call_ai", broken)

    outcome = reoptimize_cluster(cluster["cluster_id"], trigger_type="USER_CANCEL")

    assert outcome.status == "FAILED"
    assert outcome.code == "AI_UNAVAILABLE"
    assert outcome.reason
    assert outcome.to_api()["status"] == "FAILED"
    assert count_runs(db_conn, cluster["cluster_id"]) == 0


FLAT = (("MON_SAT", "NORMAL", "00:00", "24:00", 2000), ("SUNDAY", "NORMAL", "00:00", "24:00", 2000))


def test_committed_slots_keep_their_unit_price_after_the_tariff_changes(db_conn, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.auth import AuthUser, get_current_user
    from backend.main import app
    from backend.reoptimize import reoptimize_cluster

    slot0, _ = optimization_horizon()
    past, future = slot0 - timedelta(hours=1), slot0 + timedelta(hours=1)
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id, FLAT)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=past, departure=slot0 + timedelta(hours=3), status="SCHEDULED",
        )
    db_conn.commit()
    monkeypatch.setattr(
        ai_contract, "_call_ai",
        lambda snapshot: ai_answer(snapshot, [(request_id, port_id, past, 4), (request_id, port_id, future, 4)]),
    )
    # Lượt tối ưu chạy từ một giờ trước: slot ``past`` khi đó là slot tương lai.
    assert reoptimize_cluster(cluster_id, trigger_type="NEW_BOOKING", snapshot_time=past).status == "COMPLETED"
    with db_conn.cursor() as cursor:  # ADMIN đổi giá từ hôm nay
        add_tariffs(cursor, cluster_id, FLAT, scale=1.5, valid_from=datetime.now(TZ).date())
    db_conn.commit()

    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "U")
    try:
        response = TestClient(app).get(f"/api/v1/requests/{request_id}/schedule")
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 200, response.text
    slots = response.json()["slots"]
    assert [(datetime.fromisoformat(s["slot_start"]), s["unit_price_vnd"], s["slot_cost_vnd"]) for s in slots] == [
        (past, 2000.0, 2000.0),     # đã chạy: giá chốt lúc commit
        (future, 3000.0, 3000.0),   # tương lai: giá hiện hành
    ]


def _client_as(role, user_id):
    from fastapi.testclient import TestClient

    from backend.auth import AuthUser, get_current_user
    from backend.main import app

    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, role, f"{role.lower()}@sharegrid.vn", role)
    return TestClient(app)


@pytest.fixture
def _clear_overrides():
    from backend.auth import get_current_user
    from backend.main import app

    yield
    app.dependency_overrides.pop(get_current_user, None)


def test_cancel_returns_200_with_a_queued_job_and_the_job_reports_the_ai_outage(
    db_conn, cluster, monkeypatch, _clear_overrides
):
    from backend import worker

    def broken(snapshot):
        raise AIUpstreamError(503, "AI Engine is unavailable")

    monkeypatch.setattr(ai_contract, "_call_ai", broken)
    with db_conn.cursor() as cursor:
        cursor.execute("UPDATE charging_request SET status = 'SCHEDULED' WHERE request_id = %s", (cluster["request_id"],))
    db_conn.commit()
    client = _client_as("USER", cluster["user_id"])

    response = client.post(f"/api/v1/requests/{cluster['request_id']}/cancel")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "CANCELLED"
    assert body["reoptimize"]["status"] == "QUEUED"
    assert worker.run_once("test-worker") is True
    job = client.get(f"/api/v1/jobs/{body['job_id']}").json()
    assert job["status"] == "FAILED"
    assert job["error"]["code"] == "AI_UNAVAILABLE"
    assert job["error"]["message"]
    assert job["retry_at"] is not None
    mine = client.get("/api/v1/requests/me").json()["data"]
    assert [(row["request_id"], row["status"]) for row in mine] == [(cluster["request_id"], "CANCELLED")]
    assert client.post(f"/api/v1/requests/{cluster['request_id']}/cancel").status_code == 409


def test_unverifying_the_last_active_station_returns_200_and_the_job_records_why_it_failed(
    db_conn, cluster, monkeypatch, _clear_overrides
):
    from backend import worker

    monkeypatch.setattr(ai_contract, "_call_ai", lambda snapshot: ai_answer(snapshot))
    client = _client_as("ADMIN", 1)

    response = client.patch(f"/api/v1/admin/stations/{cluster['station_id']}/verify", json={"verified": False})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "PENDING"
    assert body["affected_request_ids"] == [cluster["request_id"]]
    assert body["reoptimize"]["status"] == "QUEUED"
    assert body["optimization_status"] is None
    assert worker.run_once("test-worker") is True
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT status, error_code FROM optimization_job WHERE job_id = %s", (body["job_id"],))
        assert cursor.fetchone() == ("FAILED", "SNAPSHOT_INVALID")
    db_conn.commit()
