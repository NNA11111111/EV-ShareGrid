"""Kiểm thử HTTP bằng TestClient và một worker lỗi có thể tái hiện."""

import json
from pathlib import Path
from time import perf_counter, sleep
from unittest.mock import MagicMock

import pytest

from fastapi.testclient import TestClient
from ai_engine import main
from ai_engine.normalizer import NormProblem, Solution

client=TestClient(main.app)


def fail_solver(problem: NormProblem) -> Solution:
    """Giả lập lỗi solver trong tiến trình con."""
    raise RuntimeError("Lỗi chủ động")


def slow_solver(problem: NormProblem) -> Solution:
    """Giả lập solver bỏ qua deadline."""
    sleep(10)
    return fail_solver(problem)


def snapshot() -> dict:
    """Đọc đúng dữ liệu tích hợp của backend."""
    data=json.loads((Path(__file__).resolve().parents[1]/"samples/input_snapshot.json").read_bytes())
    data["time_budget_ms"]=5000
    return data


def test_optimize_and_health() -> None:
    """Kiểm tra đường HTTP chính và phiên bản."""
    health = client.get("/health").json()
    assert "LLF" in health["algorithms"]
    assert health["default_time_budget_ms"] == 10000
    assert health["large_scenario_time_budget_ms"] == 2000
    assert health["small_scenario_request_limit"] == 300
    assert health["decompose_threshold"] == 250
    assert (health["mpc_block_minutes"], health["mpc_fine_hours"]) == (15, 2)
    resp=client.post("/ai/optimize",json=snapshot())
    assert resp.status_code==200 and resp.json()["schedules"]
    assert resp.json()["kpi"]["cap_violations"]==0 and resp.headers["x-request-id"]
    assert resp.json()["kpi"]["interruptions"] == 0
    assert resp.json()["fallback_reason"] == "NONE"


def test_schema_error() -> None:
    """Sai schema phải trả 422."""
    assert client.post("/ai/optimize",json={"cluster_id":"C"}).status_code==422


def test_solver_error(monkeypatch) -> None:
    """Worker lỗi phải trả lịch LLF có thể sử dụng.

    Tiến trình con phải import module test này (pytest, TestClient...) trước khi gọi
    fail_solver; ngân sách 5 s có lúc hết trước khi đó khi máy bận, làm kết quả thành
    TIME_BUDGET_EXHAUSTED. Ngân sách 60 s để hạn chót HTTP không bao giờ chen vào: kết quả
    chỉ còn phụ thuộc lỗi của bộ giải."""
    monkeypatch.setattr(main,"SOLVER_ENTRY",__name__+":fail_solver")
    body=client.post("/ai/optimize",json=dict(snapshot(),time_budget_ms=60_000)).json()
    assert (body["status"],body["algorithm"])==("FALLBACK","LLF")
    assert body["fallback_reason"] == "SOLVER_ERROR"
    assert body["schedules"]


def test_deadline(monkeypatch) -> None:
    """Worker thật bị treo phải bị chấm dứt và trả lịch LLF."""
    monkeypatch.setattr(main,"SOLVER_ENTRY",__name__+":slow_solver")
    data=snapshot()
    data["time_budget_ms"]=20
    pool=main.get_pool(main.SOLVER_PROCESSES)
    before=set(pool.pids())
    response=client.post("/ai/optimize",json=data)
    assert response.status_code == 200
    result = response.json()
    assert (result["status"], result["algorithm"]) == ("FALLBACK", "LLF")
    assert result["fallback_reason"] == "TIME_BUDGET_EXHAUSTED"
    assert result["schedules"]
    # solve_ms là thời gian thực: đã chờ worker tới hạn 20 ms + 0,5 s rồi mới chạy LLF.
    assert result["solve_ms"] >= 500
    assert result["stage_ms"]["worker_timeout"] >= 500
    # Worker treo bị kill; pool sinh worker mới thay thế.
    assert before - set(pool.pids())


@pytest.fixture
def timed_out_worker(monkeypatch):
    """Pool báo quá hạn (worker đã bị kill bên trong pool.run)."""
    pool = MagicMock()
    pool.run.side_effect = TimeoutError("quá hạn")
    monkeypatch.setattr(main, "get_pool", MagicMock(return_value=pool))
    return pool


def test_worker_timeout_returns_valid_llf(timed_out_worker) -> None:
    response = client.post("/ai/optimize", json=dict(snapshot(), time_budget_ms=10))
    assert response.status_code == 200
    result = response.json()
    assert (result["status"], result["algorithm"]) == ("FALLBACK", "LLF")
    assert result["fallback_reason"] == "TIME_BUDGET_EXHAUSTED"
    assert result["schedules"]
    assert result["kpi"]["cap_violations"] == 0
    assert result["kpi"]["interruptions"] == 0
    timed_out_worker.run.assert_called_once()
    assert set(result["stage_ms"]) == {"worker_timeout", "fallback_llf"}
    assert all("thuật toán dự phòng LLF vì bộ giải chính hết ngân sách thời gian" in r["explanation"]
               for r in result["request_results"])


def test_worker_timeout_returns_error_if_llf_fails(monkeypatch, timed_out_worker) -> None:
    monkeypatch.setattr(main, "evaluate", MagicMock(side_effect=RuntimeError("LLF failed")))
    response = client.post("/ai/optimize", json=snapshot())
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "ERROR"
    assert result["fallback_reason"] == "TIME_BUDGET_EXHAUSTED"
    assert not result["schedules"]


def test_benchmark() -> None:
    """Kịch bản file và inline đều trả bảng KPI."""
    for args in ({"scenario_id":"demo"},{"snapshot":snapshot()}):
        body=client.post("/ai/benchmark",json=dict(**args,algorithms=["LLF","ASAP"],repeats=2)).json()
        assert len(body["results"])==4 and len(body["summary"])==2
        assert body["summary"][0]["kpi"]["cap_violations"]==0
        assert body["summary"][0]["kpi"]["interruptions"] == 0
        assert body["summary"][0]["solve_ms_std"]>=0


def test_forecast() -> None:
    """Một giờ lịch sử vẫn trả đủ 24 điểm với cảnh báo."""
    payload={"cluster_id":snapshot()["cluster_id"],"model":"XGBOOST",
             "history":[{"hour_start":"2026-11-18T08:00:00+07:00","arrivals":3}]}
    data=client.post("/ai/forecast",json=payload).json()
    assert data["model"]=="HOURLY_MEAN" and data["warnings"] and data["metrics"] is None
    assert len(data["predictions"])==24 and data["predictions"][0]["pred_arrivals"]==3


def test_algorithm_catalog_matches_engines_and_health() -> None:
    """Danh mục API, bộ giải và /health khớp nhau; không còn tên chưa cài đặt."""
    from ai_engine.schemas import Algorithm
    from ai_engine.service import ENGINES
    names = {a.value for a in Algorithm}
    assert names == set(ENGINES)
    assert set(client.get("/health").json()["algorithms"]) == names
    for removed in ("MILP", "NSGA_II", "CP_SAT"):
        response = client.post("/ai/benchmark", json={"scenario_id": "demo", "algorithms": [removed]})
        assert response.status_code == 422


def test_pool_reuses_warm_worker_and_reports_wall_time() -> None:
    """Hai lượt liên tiếp dùng lại tiến trình nạp sẵn; solve_ms >= thời gian trong worker."""
    pool=main.get_pool(main.SOLVER_PROCESSES)
    client.post("/ai/optimize",json=snapshot())
    before=set(pool.pids())
    start=perf_counter()
    body=client.post("/ai/optimize",json=snapshot()).json()
    elapsed=(perf_counter()-start)*1000
    assert set(pool.pids())==before
    assert body["status"]!="ERROR"
    assert body["stage_ms"]["worker"]<=body["solve_ms"]<=elapsed
    assert {"normalize","solve","build","dispatch"}<=set(body["stage_ms"])


def test_forecast_train_then_predict_uses_trained_model(tmp_path, monkeypatch) -> None:
    """Huấn luyện qua API rồi dự báo: đủ 14 ngày thì dùng model đã train, có MAE/RMSE."""
    from datetime import datetime, timedelta, timezone

    from ai_engine import forecast as fc

    monkeypatch.setattr(fc, "MODELS", tmp_path)
    monkeypatch.setattr(fc.train_many, "__kwdefaults__", {**fc.train_many.__kwdefaults__, "models_dir": tmp_path})
    monkeypatch.setattr(fc.forecast, "__kwdefaults__", {**fc.forecast.__kwdefaults__, "models_dir": tmp_path})
    start = datetime(2026, 11, 1, tzinfo=timezone(timedelta(hours=7)))
    history = [{"hour_start": (start + timedelta(hours=i)).isoformat(),
                "arrivals": (5 if 17 <= (start + timedelta(hours=i)).hour < 20 else 1)} for i in range(15 * 24)]
    trained = client.post("/ai/forecast/train", json={"cluster_id": "C9", "history": history,
                                                      "models": ["RANDOM_FOREST"]})
    assert trained.status_code == 200
    body = trained.json()
    assert {r["requested_model"] for r in body["results"]} == {"HOURLY_MEAN", "RANDOM_FOREST"}
    assert all({"mae", "rmse"} <= set(r["metrics"]) for r in body["results"])
    predicted = client.post("/ai/forecast", json={"cluster_id": "C9", "history": history, "model": "BEST"}).json()
    assert predicted["model"] == body["best_model"] and predicted["metrics"]
    assert client.post("/ai/forecast/train", json={"cluster_id": "C9", "history": history,
                                                   "models": ["BEST"]}).status_code == 422
