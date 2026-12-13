"""Ticket 20 (EV-K08 phần backend): Benchmark Lab lưu kết quả thật vào ``benchmark_result``.

Chạy trên PostgreSQL thật. AI Engine (ranh giới HTTP ngoài) được thay bằng AI giả trả
``BenchmarkResponse`` hợp lệ; backend chỉ lưu đúng số AI trả về, gắn nhãn mô phỏng và
``code_version``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.routes import admin_benchmark


CLIENT = TestClient(app)
ADMIN = AuthUser(9001, "ADMIN", "admin@sharegrid.vn", "Quản trị viên")
SNAPSHOT_PATH = Path(__file__).resolve().parents[2] / "ai_engine" / "data" / "scenarios" / "demo.json"


@pytest.fixture(autouse=True)
def _fresh_pool(monkeypatch, tmp_path):
    close_pool()
    monkeypatch.setenv("AI_URL", "http://ai-engine.test")
    monkeypatch.setenv("CODE_VERSION", "abc1234")
    monkeypatch.setenv("BENCHMARK_REPORT_PATH", str(tmp_path / "missing.json"))
    app.dependency_overrides[get_current_user] = lambda: ADMIN
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


def ai_run(algorithm: str, repeat_index: int, *, solve_ms: float, shortfall: float = 0.0) -> dict:
    return {
        "algorithm": algorithm,
        "repeat_index": repeat_index,
        "result": {
            "status": "OPTIMAL" if algorithm != "LLF" else "FALLBACK",
            "algorithm": algorithm,
            "fallback_reason": "NONE",
            "solve_ms": solve_ms,
            "kpi": {
                "total_shortfall_kwh": shortfall, "total_cost_vnd": 5500.0, "peak_power_kw": 3.0,
                "on_time_rate": 1.0, "fairness": 1.0, "cap_violations": 0, "interruptions": 0,
            },
            "request_results": [
                {"request_id": rid, "allocated_kwh": 0.5, "shortfall_kwh": 0.0, "expected_soc": 80.0,
                 "estimated_cost_vnd": 1000.0, "explanation": "Đủ điện trước giờ rời."}
                for rid in ("A", "B", "C")
            ],
            "schedules": [],
        },
    }


class FakeAI:
    """AI Engine giả: ghi lại payload, trả mỗi (thuật toán, lần lặp) một kết quả có solve_ms riêng."""

    def __init__(self, status_code: int = 200):
        self.calls: list[dict] = []
        self.status_code = status_code

    def __call__(self, url, *, json, timeout):  # noqa: A002 - giống chữ ký httpx.post
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        body = json
        status_code = self.status_code
        runs = [
            ai_run(alg, i, solve_ms=10.0 * (k + 1) + i)
            for k, alg in enumerate(body["algorithms"]) for i in range(body["repeats"])
        ]

        class Response:
            def __init__(self):
                self.status_code = status_code

            def json(self):
                return {"scenario_id": body["scenario_id"], "seed": body["seed"], "repeats": body["repeats"],
                        "summary": [], "results": runs}

        return Response()


class FakeHealth:
    def __init__(self, algorithms):
        self.algorithms = algorithms
        self.status_code = 200

    def __call__(self, url, *, timeout):
        assert url == "http://ai-engine.test/health"
        return self

    def json(self):
        return {"algorithms": self.algorithms}


@pytest.fixture
def fake_ai(monkeypatch) -> FakeAI:
    ai = FakeAI()
    monkeypatch.setattr(admin_benchmark.httpx, "post", ai)
    monkeypatch.setattr(admin_benchmark.httpx, "get",
                        FakeHealth(["LLF", "FCFS", "EDF", "EQUAL_SHARE", "ASAP", "MILP_MPC", "LP_MPC", "MASTER_LP"]))
    return ai


def run(**body):
    return CLIENT.post("/api/v1/admin/benchmark/run", json=body)


def test_a_run_on_an_ai_scenario_is_saved_and_read_back_by_scenario(db_conn, fake_ai):
    response = run(scenario_id="demo", algorithms=["MILP_MPC", "LLF"])

    assert response.status_code == 200, response.text
    saved = response.json()
    scenario_id = saved["scenario_id"]
    assert isinstance(scenario_id, int)
    assert saved["code_version"] == "abc1234"
    assert saved["is_simulated"] is True
    assert [(r["algorithm"], r["repeat_no"]) for r in saved["results"]] == [("MILP_MPC", 1), ("LLF", 1)]
    assert fake_ai.calls[0]["url"] == "http://ai-engine.test/ai/benchmark"
    assert fake_ai.calls[0]["json"]["scenario_id"] == "demo"

    history = CLIENT.get("/api/v1/admin/benchmark", params={"scenario_id": scenario_id})

    assert history.status_code == 200, history.text
    data = history.json()
    assert data["source"] == "benchmark_result"
    assert data["count"] == 2
    by_algorithm = {row["algorithm"]: row for row in data["results"]}
    milp = by_algorithm["MILP_MPC"]
    assert milp["scenario_id"] == scenario_id
    assert milp["repeat_no"] == 1
    assert milp["code_version"] == "abc1234"
    assert milp["is_simulated"] is True
    assert milp["measured_at"].endswith("+07:00")
    metrics = milp["metrics_json"]
    assert metrics["solve_ms"] == 10.0
    assert metrics["status"] == "OPTIMAL"
    assert metrics["algorithm"] == "MILP_MPC"
    assert metrics["total_cost_vnd"] == 5500.0
    assert metrics["cap_violations"] == 0
    assert metrics["n_requests"] == 3
    assert metrics["source_type"] == "SIMULATED"
    assert by_algorithm["LLF"]["metrics_json"]["solve_ms"] == 20.0


def test_running_the_same_scenario_and_algorithm_again_increments_repeat_no(db_conn, fake_ai):
    first = run(scenario_id="demo", algorithms=["LLF"]).json()
    again = run(scenario_id=first["scenario_id"], algorithms=["LLF", "EDF"], repeats=2)

    assert again.status_code == 200, again.text
    assert again.json()["scenario_id"] == first["scenario_id"]
    assert again.json()["scenario_created"] is False
    assert [(r["algorithm"], r["repeat_no"]) for r in again.json()["results"]] == [
        ("LLF", 2), ("LLF", 3), ("EDF", 1), ("EDF", 2),
    ]
    # Kịch bản AI đã đăng ký: chạy theo ID trong DB gửi lại đúng khóa kịch bản cho AI.
    assert fake_ai.calls[1]["json"]["scenario_id"] == "demo"
    history = CLIENT.get("/api/v1/admin/benchmark",
                         params={"scenario_id": first["scenario_id"], "algorithm": "LLF"}).json()
    assert sorted(row["repeat_no"] for row in history["results"]) == [1, 2, 3]


def test_scenarios_lists_db_rows_and_unregistered_ai_scenarios_with_runnable_flag(db_conn, fake_ai):
    with db_conn.cursor() as cursor:
        cursor.execute("INSERT INTO simulation_scenario (name, active_requests) "
                       "VALUES ('Kịch bản Thực nghiệm 777 requests', 777) RETURNING scenario_id")
        described_only = cursor.fetchone()[0]
    db_conn.commit()

    before = CLIENT.get("/api/v1/admin/benchmark/scenarios")

    assert before.status_code == 200, before.text
    rows = before.json()["data"]
    [seeded] = [r for r in rows if r["scenario_id"] == described_only]
    assert seeded["runnable"] is False
    assert seeded["is_simulated"] is True
    assert seeded["active_requests"] == 777
    [demo] = [r for r in rows if r["ai_scenario_id"] == "demo"]
    assert demo["scenario_id"] is None and demo["runnable"] is True

    saved = run(scenario_id="demo", algorithms=["LLF"]).json()
    after = CLIENT.get("/api/v1/admin/benchmark/scenarios").json()["data"]

    [demo] = [r for r in after if r["ai_scenario_id"] == "demo"]
    assert demo["scenario_id"] == saved["scenario_id"]
    assert demo["runnable"] is True and demo["run_source"] == "AI_SCENARIO"
    assert demo["result_count"] == 1
    assert demo["active_requests"] == 3
    assert demo["last_measured_at"].endswith("+07:00")


def test_a_described_only_scenario_cannot_be_run_and_an_unknown_one_is_404(db_conn, fake_ai):
    with db_conn.cursor() as cursor:
        cursor.execute("INSERT INTO simulation_scenario (name, active_requests) "
                       "VALUES ('Chỉ mô tả', 333) RETURNING scenario_id")
        described_only = cursor.fetchone()[0]
    db_conn.commit()

    not_runnable = run(scenario_id=described_only, algorithms=["LLF"])
    missing = run(scenario_id=described_only + 1000, algorithms=["LLF"])

    assert not_runnable.status_code == 409
    assert not_runnable.json()["detail"]["code"] == "BENCHMARK_SCENARIO_NOT_RUNNABLE"
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "BENCHMARK_SCENARIO_NOT_FOUND"
    assert fake_ai.calls == []


def test_an_inline_snapshot_becomes_a_rerunnable_scenario(db_conn, fake_ai):
    snapshot = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))

    first = run(scenario_id="page20", algorithms=["LLF"], snapshot=snapshot)
    second = run(scenario_id="page20", algorithms=["LLF"], snapshot=snapshot)
    by_id = run(scenario_id=first.json()["scenario_id"], algorithms=["LLF"])

    assert first.status_code == 200, first.text
    assert first.json()["scenario_created"] is True
    assert second.json()["scenario_id"] == first.json()["scenario_id"]
    assert by_id.status_code == 200, by_id.text
    assert [r["repeat_no"] for r in by_id.json()["results"]] == [3]
    assert fake_ai.calls[2]["json"]["snapshot"] == fake_ai.calls[0]["json"]["snapshot"]


def test_inline_without_snapshot_is_rejected(db_conn, fake_ai):
    response = run(scenario_id="inline", algorithms=["LLF"])

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "BENCHMARK_INPUT_REQUIRED"


def test_a_failed_ai_call_saves_nothing(db_conn, monkeypatch):
    def unreachable(url, **kwargs):
        raise admin_benchmark.httpx.ConnectError("down")

    monkeypatch.setattr(admin_benchmark.httpx, "post", unreachable)

    response = run(scenario_id="demo", algorithms=["LLF"])

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "AI_UNAVAILABLE"
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT (SELECT count(*) FROM benchmark_result), (SELECT count(*) FROM simulation_scenario)")
        assert cursor.fetchone() == (0, 0)


def test_a_run_is_recorded_in_the_audit_log(db_conn, fake_ai):
    saved = run(scenario_id="demo", algorithms=["LLF", "EDF"]).json()

    entries = CLIENT.get("/api/v1/admin/audit-logs", params={"action": "BENCHMARK_RUN"}).json()["data"]

    [entry] = entries
    assert entry["actor_user_id"] == ADMIN.user_id
    assert entry["entity_type"] == "simulation_scenario"
    assert entry["entity_id"] == saved["scenario_id"]
    assert entry["new_value"]["algorithms"] == ["LLF", "EDF"]
    assert entry["new_value"]["code_version"] == "abc1234"
    assert entry["new_value"]["benchmark_ids"] == [r["benchmark_id"] for r in saved["results"]]


def test_the_json_report_is_only_a_fallback_while_the_table_is_empty(db_conn, fake_ai, monkeypatch, tmp_path):
    report = tmp_path / "benchmark_real.json"
    report.write_text(json.dumps({"seed": 42, "milestones": []}), encoding="utf-8")
    monkeypatch.setenv("BENCHMARK_REPORT_PATH", str(report))

    empty = CLIENT.get("/api/v1/admin/benchmark").json()
    run(scenario_id="demo", algorithms=["LLF"])
    filled = CLIENT.get("/api/v1/admin/benchmark").json()

    assert empty == {"source": "benchmark_real.json", "data": {"seed": 42, "milestones": []}}
    assert filled["source"] == "benchmark_result"
    assert filled["count"] == 1


def test_only_admin_can_use_the_benchmark_lab(db_conn, fake_ai):
    app.dependency_overrides[get_current_user] = lambda: AuthUser(5, "HOST", "host@sharegrid.vn", "Chủ trạm")

    assert CLIENT.get("/api/v1/admin/benchmark").status_code == 403
    assert CLIENT.get("/api/v1/admin/benchmark/scenarios").status_code == 403
    assert run(scenario_id="demo", algorithms=["LLF"]).status_code == 403
    assert fake_ai.calls == []


def test_a_sequence_left_behind_by_old_seed_data_is_reported_as_409_not_503(db_conn, fake_ai):
    with db_conn.cursor() as cursor:
        cursor.execute("INSERT INTO simulation_scenario (scenario_id, name, active_requests) VALUES (1, 'Cũ', 100)")
        cursor.execute("SELECT setval(pg_get_serial_sequence('simulation_scenario', 'scenario_id'), 1, false)")
    db_conn.commit()

    response = run(scenario_id="demo", algorithms=["LLF"])

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "BENCHMARK_ID_CONFLICT"


def test_scenarios_list_the_algorithms_the_ai_engine_reports(db_conn, fake_ai, monkeypatch):
    monkeypatch.setattr(admin_benchmark.httpx, "get", FakeHealth(["LLF", "FCFS", "MILP_MPC", "NSGA_II"]))

    body = CLIENT.get("/api/v1/admin/benchmark/scenarios").json()

    assert body["algorithms"] == ["MILP_MPC", "LLF", "FCFS"]
    assert body["algorithms_source"] == "AI_ENGINE"


def test_scenarios_fall_back_to_the_contract_when_the_ai_engine_is_down(db_conn, fake_ai, monkeypatch):
    def down(url, *, timeout):
        raise admin_benchmark.httpx.ConnectError("down")

    monkeypatch.setattr(admin_benchmark.httpx, "get", down)

    body = CLIENT.get("/api/v1/admin/benchmark/scenarios").json()

    assert body["algorithms"] == [algorithm.value for algorithm in admin_benchmark.Algorithm]
    assert "NSGA_II" not in body["algorithms"] and "CP_SAT" not in body["algorithms"]
    assert body["algorithms_source"] == "CONTRACT"


def test_a_seeded_100_request_scenario_runs_per_cluster_and_saves_one_merged_result(db_conn, fake_ai):
    with db_conn.cursor() as cursor:
        cursor.execute("INSERT INTO simulation_scenario (name, seed, active_requests) "
                       "VALUES ('Kịch bản Test 100 requests', 42, 100) RETURNING scenario_id")
        scenario_id = cursor.fetchone()[0]
    db_conn.commit()

    listed = CLIENT.get("/api/v1/admin/benchmark/scenarios").json()["data"]
    [row] = [r for r in listed if r["scenario_id"] == scenario_id]
    assert row["runnable"] is True and row["run_source"] == "SCENARIO_FILE"

    response = run(scenario_id=scenario_id, algorithms=["LLF"])

    assert response.status_code == 200, response.text
    sent = [call["json"] for call in fake_ai.calls]
    assert [call["scenario_id"] for call in sent] == [f"db-{scenario_id}-c1", f"db-{scenario_id}-c2"]
    assert sum(len(call["snapshot"]["requests"]) for call in sent) == 100
    assert all(call["snapshot"]["tariffs"] for call in sent)
    [saved] = response.json()["results"]
    metrics = saved["metrics_json"]
    assert metrics["n_requests"] == 100
    assert metrics["solve_ms"] == 20.0
    assert metrics["total_cost_vnd"] == 11000.0
    assert sorted(metrics["cluster_results"]) == ["1", "2"]
    assert metrics["is_simulated"] is True
    [summary] = response.json()["summary"]
    assert summary["algorithm"] == "LLF" and summary["actual_algorithms"] == ["LLF"]
