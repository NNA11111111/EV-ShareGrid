"""Ma trận 9 case kiểm chứng (CLAUDE.md §9) chạy đầu-cuối: route HTTP → PostgreSQL thật →
worker → AI Engine thật (service ``ai-engine`` trong docker-compose.test.yml, MILP OR-Tools qua
HTTP ``/ai/optimize``) → lịch đã ghi.

Tên test khớp từng case:

| CLAUDE.md §9       | test                     |
|--------------------|--------------------------|
| New joins old      | test_new_joins_old       |
| Old charging       | test_old_charging        |
| Terminal excluded  | test_terminal_excluded   |
| Cross-cluster      | test_cross_cluster       |
| Tie-break          | test_tie_break           |
| Capacity conflict  | test_capacity_conflict   |
| Concurrent booking | test_concurrent_booking  |
| Solver timeout     | test_solver_timeout      |
| Schedule change    | test_schedule_change     |

Riêng Solver timeout chạy ``ai_engine.main`` trong tiến trình test với bộ giải chính luôn treo
(fixture ``ai_with_hanging_solver``) để nhánh hết thời gian của AI Engine xảy ra tất định.

Cùng case ở mức solver thuần: ``ai_engine/tests/test_acceptance.py``. Chạy qua
``scripts/test.sh``; thiếu TEST_DATABASE_URL (chạy ngoài harness) thì bị bỏ qua.
"""

from __future__ import annotations

import os
import threading
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from backend import ai_contract, worker
from backend.ai_contract import optimization_horizon
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.tests.test_idempotency import add_user_with_vehicle
from backend.tests.test_job_worker import concurrently
from backend.tests.test_tariff_book import add_cluster, add_request, add_slots, add_tariffs


TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CLIENT = TestClient(app)
EPS = 1e-6


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def real_ai(db_conn, monkeypatch):
    """Worker gọi AI Engine thật qua HTTP; ghi lại (snapshot, kết quả) của từng lượt giải.

    Ngoài harness ``db_conn`` đã bỏ qua test; trong harness thiếu AI thì đỏ, không bỏ qua
    im lặng (CI phải chạy đủ 9 case).
    """
    url = os.getenv("TEST_AI_URL", "").strip()
    if not url:
        pytest.fail("Thiếu TEST_AI_URL: docker-compose.test.yml phải chạy service ai-engine cho backend-tests")
    monkeypatch.setenv("AI_URL", url)
    calls = []
    call_ai = ai_contract._call_ai

    def recording_call_ai(snapshot):
        result = call_ai(snapshot)
        calls.append((snapshot, result))
        return result

    monkeypatch.setattr(ai_contract, "_call_ai", recording_call_ai)
    return calls


# ---------------------------------------------------------------- dữ liệu

def add_station(cursor, cluster_id, *, ports=2, port_kw=7, station_kw=22, name="ShareGrid Bạch Đằng"):
    """Trạm 24h ACTIVE đã duyệt, ``ports`` cổng Type2 liên tục; trả (station_id, [port_id...])."""
    cursor.execute(
        "INSERT INTO charging_station (cluster_id, name, address, province, status, verified, "
        "station_power_kw, lat, lng) VALUES (%s, %s, 'Bạch Đằng', 'Đà Nẵng', 'ACTIVE', TRUE, %s, "
        "16.07, 108.22) RETURNING station_id",
        (cluster_id, name, station_kw),
    )
    station_id = cursor.fetchone()[0]
    port_ids = []
    for index in range(ports):
        cursor.execute(
            "INSERT INTO port (station_id, port_code, connector_type, control_type, min_power_kw, "
            "max_power_kw) VALUES (%s, %s, 'Type2', 'CONTINUOUS', 0, %s) RETURNING port_id",
            (station_id, f"P{index + 1}", port_kw),
        )
        port_ids.append(cursor.fetchone()[0])
    return station_id, port_ids


def add_site(db_conn, *, ports=2, grid_limit_kw=None, name="Hải Châu – Trung tâm"):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor, name)
        if grid_limit_kw is not None:
            cursor.execute(
                "UPDATE grid_cluster SET grid_limit_kw = %s WHERE cluster_id = %s", (grid_limit_kw, cluster_id)
            )
        add_tariffs(cursor, cluster_id)
        station_id, port_ids = add_station(cursor, cluster_id, ports=ports)
    db_conn.commit()
    return {"cluster_id": cluster_id, "station_id": station_id, "port_ids": port_ids}


def add_users(db_conn, count):
    with db_conn.cursor() as cursor:
        users = [
            add_user_with_vehicle(cursor, f"user{index}@sharegrid.vn", f"43A-500.{index:02d}")
            for index in range(count)
        ]
    db_conn.commit()
    return users


def booking(user, station_id, key, *, start=timedelta(hours=1), hours=4, soc_target=60):
    """VF 5 Plus 37,23 kWh, 20→60 % ≈ 16,5 kWh: đủ trong 4 giờ ở một cổng 7 kW."""
    user_id, vehicle_id = user
    slot0, _ = optimization_horizon()
    arrival = slot0 + start
    return {
        "user_id": user_id,
        "vehicle_id": vehicle_id,
        "station_id": station_id,
        "arrival_time": arrival.isoformat(),
        "departure_time": (arrival + timedelta(hours=hours)).isoformat(),
        "soc_now": 20,
        "soc_target": soc_target,
        "idempotency_key": key,
    }


def as_user(user):
    user_id = user[0]
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "Khách")


def book(user, body):
    as_user(user)
    response = CLIENT.post("/api/v1/requests", json=body)
    assert response.status_code == 202, response.text
    return response.json()


def schedule_of(user, request_id):
    as_user(user)
    response = CLIENT.get(f"/api/v1/requests/{request_id}/schedule")
    assert response.status_code == 200, response.text
    return response.json()


def fetch(db_conn, query, params=()):
    with db_conn.cursor() as cursor:
        cursor.execute(query, params)
        rows = cursor.fetchall()
    db_conn.commit()
    return rows


def active_slots(db_conn, request_id):
    return fetch(
        db_conn,
        "SELECT port_id, slot_start, power_kw::float, version FROM schedule "
        "WHERE request_id = %s AND is_active ORDER BY slot_start",
        (request_id,),
    )


def latest_result(db_conn, request_id):
    """(allocated_kwh, shortfall_kwh, explanation) của run mới nhất có request."""
    rows = fetch(
        db_conn,
        "SELECT allocated_kwh::float, shortfall_kwh::float, explanation FROM run_request "
        "WHERE request_id = %s ORDER BY run_id DESC LIMIT 1",
        (request_id,),
    )
    return rows[0] if rows else None


def snapshot_request_ids(snapshot):
    return {int(item["request_id"]) for item in snapshot["requests"]}


def assert_hard_constraints(db_conn, cluster_id):
    """Lịch hiện hành của cụm không vi phạm cổng, trạm, cụm ở bất kỳ slot nào."""
    rows = fetch(
        db_conn,
        """
        SELECT sc.request_id, sc.port_id, sc.slot_start, sc.power_kw::float, p.max_power_kw::float,
               st.station_id, st.station_power_kw::float, gc.grid_limit_kw::float
        FROM schedule sc
        JOIN port p ON p.port_id = sc.port_id
        JOIN charging_station st ON st.station_id = p.station_id
        JOIN grid_cluster gc ON gc.cluster_id = st.cluster_id
        WHERE sc.is_active AND gc.cluster_id = %s
        """,
        (cluster_id,),
    )
    per_port, per_vehicle = defaultdict(int), defaultdict(int)
    per_station, per_cluster = defaultdict(float), defaultdict(float)
    for request_id, port_id, slot, power, port_max, station_id, station_cap, grid_limit in rows:
        assert power <= port_max + EPS, (port_id, slot, power)
        per_port[port_id, slot] += 1
        per_vehicle[request_id, slot] += 1
        per_station[station_id, slot] += power
        per_cluster[slot] += power
        assert per_station[station_id, slot] <= station_cap + EPS, (station_id, slot)
        assert per_cluster[slot] <= grid_limit + EPS, (slot, per_cluster[slot], grid_limit)
    assert max(per_port.values(), default=1) == 1
    assert max(per_vehicle.values(), default=1) == 1
    return rows


# ---------------------------------------------------------------- 9 case

def test_new_joins_old(db_conn, real_ai):
    """Request mới vào cùng pool với request cũ đã có lịch; cả hai được xếp lại chung một version."""
    site = add_site(db_conn)
    alice, bob = add_users(db_conn, 2)
    old = book(alice, booking(alice, site["station_id"], "old"))
    worker.run_until_idle("test-worker")
    old_version = active_slots(db_conn, old["request_id"])[0][3]

    new = book(bob, booking(bob, site["station_id"], "new", start=timedelta(hours=1, minutes=30)))
    worker.run_until_idle("test-worker")

    snapshot, result = real_ai[-1]
    assert snapshot_request_ids(snapshot) == {old["request_id"], new["request_id"]}
    assert result.status.value in {"OPTIMAL", "FEASIBLE"}
    for user, request_id in ((alice, old["request_id"]), (bob, new["request_id"])):
        schedule = schedule_of(user, request_id)
        assert schedule["status"] == "SCHEDULED"
        assert schedule["slots"], request_id
        assert schedule["shortfall_kwh"] == pytest.approx(0, abs=1e-3)
        assert {slot["version"] for slot in schedule["slots"]} == {int(snapshot["input_version"])}
    assert int(snapshot["input_version"]) > old_version
    # Lịch cũ không bị xóa: dòng version trước còn đó, đã inactive.
    assert fetch(
        db_conn, "SELECT COUNT(*) FROM schedule WHERE request_id = %s AND version = %s AND NOT is_active",
        (old["request_id"], old_version),
    )[0][0] > 0
    assert_hard_constraints(db_conn, site["cluster_id"])


def test_old_charging(db_conn, real_ai):
    """Xe đang sạc giữ cổng và slot hiện tại; chỉ phần điện còn lại được xếp."""
    site = add_site(db_conn)
    p1 = site["port_ids"][0]
    slot0, _ = optimization_horizon()
    started = slot0 - timedelta(minutes=45)
    with db_conn.cursor() as cursor:
        _owner, charging_id = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=started,
            departure=started + timedelta(hours=4), energy_kwh=12, status="CHARGING",
        )
        add_slots(cursor, charging_id, p1, started, 4)  # 3 slot đã qua + slot hiện tại, 7 kW
        cursor.execute(
            "INSERT INTO charging_session (request_id, port_id, start_time, soc_start, energy_kwh, "
            "status, is_simulated) VALUES (%s, %s, %s, 20, 5, 'IN_PROGRESS', TRUE)",
            (charging_id, p1, started),
        )
    db_conn.commit()
    (bob,) = add_users(db_conn, 1)

    new = book(bob, booking(bob, site["station_id"], "bob", start=timedelta(minutes=15)))
    worker.run_until_idle("test-worker")

    snapshot, _result = real_ai[-1]
    charging = next(r for r in snapshot["requests"] if int(r["request_id"]) == charging_id)
    assert charging["status"] == "CHARGING"
    assert charging["energy_delivered_kwh"] == pytest.approx(5)
    assert int(charging["locked_port_id"]) == p1
    slots = active_slots(db_conn, charging_id)
    assert {port for port, *_ in slots} == {p1}
    # 3 slot đã qua giữ nguyên (lịch sử); slot hiện tại đang cấp điện được giữ.
    assert [s[1] for s in slots if s[1] < slot0] == [started + timedelta(minutes=15 * i) for i in range(3)]
    assert (p1, slot0, 7.0) in {(s[0], s[1], s[2]) for s in slots}
    allocated, shortfall, _ = latest_result(db_conn, charging_id)
    assert allocated + shortfall == pytest.approx(12 - 5, abs=1e-3)  # E_remaining = needed − delivered
    future_kwh = sum(power * 0.25 for _port, start, power, _v in slots if start >= slot0)
    assert future_kwh == pytest.approx(allocated, abs=1e-3)
    assert fetch(db_conn, "SELECT status FROM charging_request WHERE request_id = %s", (charging_id,)) == [
        ("CHARGING",)
    ]
    assert active_slots(db_conn, new["request_id"]), "xe mới vẫn được xếp ở cổng còn lại"
    assert_hard_constraints(db_conn, site["cluster_id"])


def test_terminal_excluded(db_conn, real_ai):
    """DONE/CANCELLED/FAILED/NO_SHOW không vào snapshot, không có lịch mới; lịch sử giữ nguyên."""
    site = add_site(db_conn, ports=1)
    p1 = site["port_ids"][0]
    slot0, _ = optimization_horizon()
    terminal = {}
    with db_conn.cursor() as cursor:
        for index, status in enumerate(("DONE", "CANCELLED", "FAILED", "NO_SHOW")):
            arrival = slot0 + timedelta(hours=1, minutes=index)  # email/biển số của add_request khác nhau
            _user, request_id = add_request(
                cursor, site["cluster_id"], site["station_id"], arrival=arrival,
                departure=arrival + timedelta(hours=4), status=status,
            )
            terminal[request_id] = status
        # Lịch cũ của request đã hủy còn sót ở trạng thái active trên đúng khung bob cần.
        cancelled = next(r for r, s in terminal.items() if s == "CANCELLED")
        add_slots(cursor, cancelled, p1, slot0 + timedelta(hours=1), 8)
    db_conn.commit()
    (bob,) = add_users(db_conn, 1)

    new = book(bob, booking(bob, site["station_id"], "bob"))
    worker.run_until_idle("test-worker")

    snapshot, _result = real_ai[-1]
    assert snapshot_request_ids(snapshot) == {new["request_id"]}
    for request_id, status in terminal.items():
        assert active_slots(db_conn, request_id) == []
        assert latest_result(db_conn, request_id) is None
        assert fetch(db_conn, "SELECT status FROM charging_request WHERE request_id = %s", (request_id,)) == [
            (status,)
        ]
    # Giải phóng tài nguyên nhưng không xóa lịch sử.
    assert fetch(db_conn, "SELECT COUNT(*) FROM schedule WHERE request_id = %s", (cancelled,)) == [(8,)]
    schedule = schedule_of(bob, new["request_id"])
    assert schedule["slots"] and schedule["shortfall_kwh"] == pytest.approx(0, abs=1e-3)
    assert_hard_constraints(db_conn, site["cluster_id"])


def test_cross_cluster(db_conn, real_ai):
    """Đặt lịch ở cụm A chỉ giải cụm A; lịch, version và thông báo của cụm B không đổi."""
    site_a = add_site(db_conn, name="Hải Châu – Trung tâm")
    site_b = add_site(db_conn, name="Sơn Trà – Ven biển")
    alice, bob = add_users(db_conn, 2)
    in_b = book(bob, booking(bob, site_b["station_id"], "b"))
    worker.run_until_idle("test-worker")
    b_rows = fetch(
        db_conn, "SELECT schedule_id, version FROM schedule WHERE request_id = %s AND is_active ORDER BY 1",
        (in_b["request_id"],),
    )
    b_jobs = fetch(db_conn, "SELECT COUNT(*) FROM optimization_job WHERE cluster_id = %s", (site_b["cluster_id"],))
    assert b_rows

    in_a = book(alice, booking(alice, site_a["station_id"], "a"))
    worker.run_until_idle("test-worker")

    snapshot, _result = real_ai[-1]
    assert int(snapshot["cluster_id"]) == site_a["cluster_id"]
    assert {int(s["station_id"]) for s in snapshot["stations"]} == {site_a["station_id"]}
    assert snapshot_request_ids(snapshot) == {in_a["request_id"]}
    assert fetch(
        db_conn, "SELECT cluster_id FROM optimization_job WHERE job_id = %s", (in_a["job_id"],)
    ) == [(site_a["cluster_id"],)]
    assert fetch(
        db_conn, "SELECT schedule_id, version FROM schedule WHERE request_id = %s AND is_active ORDER BY 1",
        (in_b["request_id"],),
    ) == b_rows
    assert fetch(
        db_conn, "SELECT COUNT(*) FROM optimization_job WHERE cluster_id = %s", (site_b["cluster_id"],)
    ) == b_jobs
    assert fetch(db_conn, "SELECT COUNT(*) FROM notification WHERE user_id = %s", (bob[0],)) == [(0,)]
    assert {port for port, *_ in active_slots(db_conn, in_a["request_id"])} <= set(site_a["port_ids"])


def test_tie_break(db_conn, real_ai):
    """Hai request giống hệt nhau tranh một cổng: kết quả theo request_id, ổn định khi giải lại."""
    site = add_site(db_conn, ports=1)
    alice, bob = add_users(db_conn, 2)
    # Cùng xe, cùng khung 2 giờ, cùng SOC: cổng 7 kW chỉ có 14 kWh cho 2 × 16,5 kWh.
    first = book(alice, booking(alice, site["station_id"], "a", hours=2))
    second = book(bob, booking(bob, site["station_id"], "b", hours=2))
    assert first["request_id"] < second["request_id"]
    worker.run_until_idle("test-worker")

    def outcome():
        return {
            request_id: (latest_result(db_conn, request_id)[1],
                         [(port, start, power) for port, start, power, _v in active_slots(db_conn, request_id)])
            for request_id in (first["request_id"], second["request_id"])
        }

    before = outcome()
    shortfall_first = before[first["request_id"]][0]
    shortfall_second = before[second["request_id"]][0]
    assert shortfall_first + shortfall_second > 0
    # Tie-break priority → slack → deadline → arrival → request_id: request_id nhỏ không chịu thiệt hơn.
    assert shortfall_first <= shortfall_second + 1e-3

    with db_conn.cursor() as cursor:
        from backend.jobs import enqueue_optimization

        enqueue_optimization(cursor, site["cluster_id"], "PERIODIC")
    db_conn.commit()
    worker.run_until_idle("test-worker")

    assert len(real_ai) == 2
    after = outcome()
    for request_id in before:
        assert after[request_id][0] == pytest.approx(before[request_id][0], abs=1e-3)
        assert after[request_id][1] == before[request_id][1]
    assert fetch(db_conn, "SELECT COUNT(*) FROM notification WHERE type = 'SCHEDULE_CHANGED'") == [(0,)]


def test_capacity_conflict(db_conn, real_ai):
    """Trần cụm 5 kW không đủ cho hai xe: không nới trần, phần thiếu ghi shortfall có giải thích."""
    site = add_site(db_conn, ports=2, grid_limit_kw=5)
    alice, bob = add_users(db_conn, 2)
    requests = [
        (alice, book(alice, booking(alice, site["station_id"], "a"))["request_id"]),
        (bob, book(bob, booking(bob, site["station_id"], "b"))["request_id"]),
    ]
    worker.run_until_idle("test-worker")

    _snapshot, result = real_ai[-1]
    assert result.status.value in {"OPTIMAL", "FEASIBLE"}
    assert result.kpi.cap_violations == 0
    rows = assert_hard_constraints(db_conn, site["cluster_id"])
    assert max(sum(r[3] for r in rows if r[2] == slot) for slot in {r[2] for r in rows}) == pytest.approx(5)
    total_shortfall = 0.0
    for user, request_id in requests:
        schedule = schedule_of(user, request_id)
        total_shortfall += schedule["shortfall_kwh"]
        assert schedule["solver_status"] in {"OPTIMAL", "FEASIBLE"}
        if schedule["shortfall_kwh"] > EPS:
            assert "cụm" in schedule["explanation"], schedule["explanation"]
    # 2 × 16,5 kWh cần, cụm chỉ cho 5 kW × 4 giờ = 20 kWh.
    assert total_shortfall == pytest.approx(2 * 0.4 * 37.23 / 0.9 - 20, abs=0.05)


def test_concurrent_booking(db_conn, real_ai):
    """10 người đặt cùng lúc ở một cụm: 0 request trùng, mọi request có lịch, 0 vi phạm cổng/trần."""
    site = add_site(db_conn, ports=4)
    users = add_users(db_conn, 10)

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
                json=booking(user, site["station_id"], f"burst-{i}", start=timedelta(minutes=15 * (i % 4))),
                headers={"X-Test-User": str(user[0])},
            )
            for i, user in enumerate(users)
        ])
    finally:
        stop.set()
        runner.join(120)
    worker.run_until_idle("drain")

    assert [r.status_code for r in responses] == [202] * 10, [r.text for r in responses]
    request_ids = {r.json()["request_id"] for r in responses}
    assert len(request_ids) == 10
    assert 1 <= len(real_ai) <= 10
    last_snapshot, last_result = real_ai[-1]
    assert snapshot_request_ids(last_snapshot) == request_ids  # lượt cuối giải cả pool
    assert last_result.kpi.cap_violations == 0
    assert set(fetch(db_conn, "SELECT status FROM charging_request")) == {("SCHEDULED",)}
    assert {status for (status,) in fetch(db_conn, "SELECT status FROM optimization_job")} <= {
        "COMPLETED", "SUPERSEDED"
    }
    assert fetch(db_conn, "SELECT status, COUNT(*) FROM outbox_event GROUP BY status") == [("PUBLISHED", 10)]
    # Lịch hiện hành của mọi request đến từ đúng một version mới nhất (không commit kết quả stale).
    versions = fetch(db_conn, "SELECT DISTINCT version FROM schedule WHERE is_active")
    assert versions == [(int(last_snapshot["input_version"]),)]
    assert_hard_constraints(db_conn, site["cluster_id"])


@pytest.fixture
def ai_with_hanging_solver(monkeypatch):
    """AI Engine thật (``ai_engine.main``) trong tiến trình test, bộ giải chính luôn treo.

    Ngân sách 1 ms với MILP thật làm case chập chờn (máy nhanh thì tiến trình con xong trước
    hạn chót, LLF hạt giống bị cắt còn lịch rỗng). Ở đây bộ giải chính không bao giờ xong nên
    AI Engine luôn đi đúng nhánh hết thời gian của nó: dừng tiến trình con, giải lại bằng LLF,
    trả FALLBACK. Backend vẫn gọi qua ``ai_contract._call_ai`` (HTTP client thật), chỉ thay
    đường truyền bằng TestClient. Trả danh sách OptimizeResponse của từng lượt.
    """
    from ai_engine import main as ai_main
    from ai_engine.schemas import OptimizeResponse

    monkeypatch.setattr(ai_main, "SOLVER_ENTRY", "backend.tests.hanging_solver:solve")
    monkeypatch.setenv("AI_URL", "http://ai-engine-in-process")
    engine = TestClient(ai_main.app)
    results = []

    def post(url, json, timeout):  # noqa: A002 - chữ ký httpx.post
        assert url == "http://ai-engine-in-process/ai/optimize"
        response = engine.post("/ai/optimize", json={**json, "time_budget_ms": 200})
        results.append(OptimizeResponse.model_validate(response.json()))
        return response

    monkeypatch.setattr(ai_contract.httpx, "post", post)
    return results


def test_solver_timeout(db_conn, ai_with_hanging_solver):
    """Solver hết ngân sách thời gian: trả lịch LLF với status FALLBACK, không OPTIMAL giả."""
    site = add_site(db_conn)
    (alice,) = add_users(db_conn, 1)

    created = book(alice, booking(alice, site["station_id"], "a"))
    worker.run_until_idle("test-worker")

    [result] = ai_with_hanging_solver
    assert result.status.value == "FALLBACK"
    assert result.algorithm == "LLF"
    assert result.fallback_reason.value == "TIME_BUDGET_EXHAUSTED"
    assert fetch(
        db_conn, "SELECT status, algorithm FROM optimization_run WHERE job_id = %s", (created["job_id"],)
    ) == [("FALLBACK", "LLF")]
    as_user(alice)
    assert CLIENT.get(f"/api/v1/jobs/{created['job_id']}").json()["status"] == "COMPLETED"
    schedule = schedule_of(alice, created["request_id"])
    assert schedule["solver_status"] == "FALLBACK" and schedule["algorithm"] == "LLF"
    assert schedule["status"] == "SCHEDULED" and schedule["slots"]
    assert_hard_constraints(db_conn, site["cluster_id"])


def test_schedule_change(db_conn, real_ai):
    """Cổng đang được xếp vào bảo trì: lịch chuyển cổng ở version mới, dòng cũ inactive, có thông báo."""
    site = add_site(db_conn)
    p1, p2 = site["port_ids"]
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO app_user (role, full_name, email) VALUES ('HOST', 'Chủ trạm', 'host@sharegrid.vn') "
            "RETURNING user_id"
        )
        host_id = cursor.fetchone()[0]
        cursor.execute("UPDATE charging_station SET owner_id = %s WHERE station_id = %s", (host_id, site["station_id"]))
    db_conn.commit()
    (alice,) = add_users(db_conn, 1)
    created = book(alice, booking(alice, site["station_id"], "a"))
    worker.run_until_idle("test-worker")
    before = active_slots(db_conn, created["request_id"])
    old_port, old_version = before[0][0], before[0][3]
    other_port = p2 if old_port == p1 else p1

    app.dependency_overrides[get_current_user] = lambda: AuthUser(host_id, "HOST", "host@sharegrid.vn", "Chủ trạm")
    down = CLIENT.patch(f"/api/v1/host/ports/{old_port}/status", json={"status": "MAINTENANCE"})
    assert down.status_code == 200, down.text
    worker.run_until_idle("test-worker")

    after = active_slots(db_conn, created["request_id"])
    new_version = int(real_ai[-1][0]["input_version"])
    assert new_version > old_version
    assert after and {port for port, *_ in after} == {other_port}
    assert {version for *_, version in after} == {new_version}
    # Lịch cũ còn để truy vết, không còn active.
    assert fetch(
        db_conn, "SELECT COUNT(*), BOOL_OR(is_active) FROM schedule WHERE request_id = %s AND version = %s",
        (created["request_id"], old_version),
    ) == [(len(before), False)]
    notices = fetch(
        db_conn, "SELECT request_id, payload_json FROM notification WHERE user_id = %s AND type = 'SCHEDULE_CHANGED'",
        (alice[0],),
    )
    assert len(notices) == 1
    assert notices[0][0] == created["request_id"]
    assert int(notices[0][1]["version"]) == new_version
    schedule = schedule_of(alice, created["request_id"])
    assert {slot["version"] for slot in schedule["slots"]} == {new_version}
    assert schedule["shortfall_kwh"] == pytest.approx(0, abs=1e-3)
    assert_hard_constraints(db_conn, site["cluster_id"])
