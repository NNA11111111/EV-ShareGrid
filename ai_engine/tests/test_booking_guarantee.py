"""EV-N06: cam kết kWh khi CONFIRMED, kiểm tra khả thi cho xe mới, làm tròn theo giờ."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ai_engine.baselines import solve_llf
from ai_engine.feasibility import check_feasibility
from ai_engine.main import app
from ai_engine.normalizer import hour_slot, normalize
from ai_engine.optimizer_milp import solve_lp, solve_master_lp, solve_milp
from ai_engine.schemas import FallbackReason, FeasibilityRequest, OptimizeRequest, SolverStatus
from ai_engine.service import evaluate
from ai_engine.validator import validate_solution

T0 = datetime.fromisoformat("2026-11-18T17:00:00+07:00")
FLAT = [{"start_time": "00:00", "end_time": "24:00", "price_vnd_kwh": 2400}]


def at(slot: int) -> str:
    return (T0 + timedelta(minutes=15 * slot)).isoformat()


def port(pid: str, kw: float = 7, status: str = "ACTIVE", control: str = "CONTINUOUS") -> dict[str, Any]:
    return {"port_id": pid, "connector_type": "CCS2", "control_type": control,
            "min_power_kw": kw if control == "ON_OFF_SWITCH" else 0, "max_power_kw": kw, "status": status}


def car(rid: str, need: float, a: int, d: int, *, station: str = "S1", status: str = "PENDING",
        priority: float = 1, committed: float | None = None, **extra: Any) -> dict[str, Any]:
    row = {"request_id": rid, "station_id": station, "connector_type": "CCS2", "vehicle_max_kw": 7,
           "arrival_time": at(a), "departure_time": at(d), "energy_needed_kwh": need,
           "energy_delivered_kwh": 0, "priority_weight": priority, "status": status,
           "battery_capacity_kwh": 50, "current_soc_pct": 20, "eta": 1}
    if committed is not None:
        row["committed_kwh"] = committed
    row.update(extra)
    return row


def snapshot(requests: list[dict[str, Any]], *, stations: list[dict[str, Any]] | None = None,
             grid: float = 7, slots: int = 16, budget: int = 5000) -> OptimizeRequest:
    stations = stations or [{"station_id": "S1", "station_power_kw": 7, "open_time": at(0),
                             "close_time": at(slots), "ports": [port("P1")]}]
    return OptimizeRequest.model_validate({
        "cluster_id": "C", "input_version": 1, "snapshot_time": T0.isoformat(), "slot_minutes": 15,
        "horizon_slots": slots, "grid_limit_kw": grid, "time_budget_ms": budget, "stations": stations,
        "tariffs": FLAT, "requests": requests})


def energy(sol, rid: str) -> float:
    return sum(kw * 0.25 for (r, _, _), kw in sol.power.items() if r == rid)


def conflict(committed: float | None) -> OptimizeRequest:
    """Một cổng 7 kW trong 1 giờ (7 kWh). Xe A đã xác nhận, xe B mới có priority cao hơn."""
    return snapshot([car("A", 7, 0, 4, status="CONFIRMED", committed=committed),
                     car("B", 7, 0, 4, priority=3)], slots=4)


# --- Hợp đồng và chuẩn hóa -------------------------------------------------------------

def test_committed_kwh_cannot_exceed_need() -> None:
    with pytest.raises(ValidationError, match="committed_kwh"):
        snapshot([car("A", 5, 0, 4, status="CONFIRMED", committed=6)])


def test_commitment_only_for_confirmed_or_charging_and_before_commit_until() -> None:
    p = normalize(snapshot([
        car("A", 7, 0, 8, status="CONFIRMED", committed=6, energy_delivered_kwh=1),
        car("B", 7, 0, 8, status="SCHEDULED", committed=6),
        car("C", 7, 0, 8, status="CONFIRMED", committed=6, commit_until=at(0)),
    ]))
    assert p.requests["A"].commit_kwh == pytest.approx(5)  # Trừ phần đã nạp trước snapshot.
    assert not p.requests["A"].commit_soft
    assert p.requests["B"].commit_kwh == 0  # Chưa xác nhận thì chưa cam kết.
    assert p.requests["C"].commit_kwh == 0  # Hết hiệu lực.


def test_commitment_softened_on_port_fault_or_physically_impossible() -> None:
    faulty = [{"station_id": "S1", "station_power_kw": 14, "open_time": at(0), "close_time": at(16),
               "ports": [port("P1"), port("P2", status="MAINTENANCE")]}]
    p = normalize(snapshot([car("A", 7, 0, 8, status="CONFIRMED", committed=6)], stations=faulty, grid=14))
    assert p.requests["A"].commit_soft
    late = normalize(snapshot([car("A", 7, 0, 2, status="CONFIRMED", committed=6)]))  # 2 slot × 7 kW = 3,5 kWh.
    assert late.requests["A"].commit_soft


# --- Ràng buộc cứng trong các solver -------------------------------------------------------

def test_without_commitment_milp_gives_capacity_to_higher_priority_car() -> None:
    p = normalize(conflict(None))
    sol = solve_milp(p)
    assert energy(sol, "A") < 5


@pytest.mark.parametrize("solver", [solve_milp, solve_lp, solve_master_lp, solve_llf])
def test_confirmed_car_keeps_committed_kwh(solver) -> None:
    p = normalize(conflict(5))
    sol = solver(p)
    report = validate_solution(p, sol, strict=sol.algorithm.value != "LLF")
    assert report.ok, report.violations
    assert energy(sol, "A") >= 5 - 1e-3
    assert report.commitment_breaches == []


def test_validator_strict_rejects_hard_breach_but_lenient_reports_it() -> None:
    p = normalize(conflict(5))
    sol = solve_milp(normalize(conflict(None)))  # Lịch không có cam kết: A dưới 5 kWh.
    lenient = validate_solution(p, sol)
    strict = validate_solution(p, sol, strict=True)
    assert lenient.ok and lenient.commitment_breaches == ["A"]
    assert not strict.ok and any(v.code == "COMMITMENT" for v in strict.violations)


def test_jointly_infeasible_commitments_fall_back_to_llf_with_reason() -> None:
    req = snapshot([car("A", 7, 0, 4, status="CONFIRMED", committed=6),
                    car("B", 7, 0, 4, status="CONFIRMED", committed=6)], slots=4)
    result = evaluate(req, solve_milp)
    assert result.status == SolverStatus.FALLBACK
    assert result.fallback_reason == FallbackReason.COMMITMENT_INFEASIBLE
    assert result.kpi.commitment_breaches == 1
    broken = [r for r in result.request_results if r.commitment_met is False]
    assert len(broken) == 1 and "Không giữ được cam kết" in broken[0].explanation
    assert "giữ đủ mọi số kWh đã cam kết" in broken[0].explanation


def test_port_fault_breaks_commitment_softly_with_urgent_text() -> None:
    stations = [{"station_id": "S1", "station_power_kw": 7, "open_time": at(0), "close_time": at(4),
                 "ports": [port("P1"), port("P2", status="OFFLINE")]}]
    req = snapshot([car("A", 7, 0, 4, status="CONFIRMED", committed=6),
                    car("B", 7, 0, 4, status="CONFIRMED", committed=6)], stations=stations, slots=4)
    result = evaluate(req, solve_milp)
    # Cam kết hạ thành phạt nặng nên MILP vẫn trả lịch của chính nó, không rơi về LLF.
    assert result.status in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE)
    assert result.kpi.cap_violations == 0
    assert result.kpi.commitment_breaches >= 1
    # Tổng phần thiếu so với cam kết nhỏ nhất: dùng hết 7 kWh của cổng còn chạy.
    assert sum(r.allocated_kwh for r in result.request_results) == pytest.approx(7)
    for broken in (r for r in result.request_results if r.commitment_met is False):
        assert "cổng hoặc trạm gặp sự cố" in broken.explanation


def test_kept_commitment_is_explained() -> None:
    result = evaluate(conflict(5), solve_milp)
    a = next(r for r in result.request_results if r.request_id == "A")
    assert a.committed_kwh == pytest.approx(5) and a.commitment_met is True
    assert "Giữ đủ 5 kWh đã cam kết" in a.explanation
    b = next(r for r in result.request_results if r.request_id == "B")
    assert b.committed_kwh is None and b.commitment_met is None
    assert result.kpi.commitment_breaches == 0


# --- Làm tròn theo giờ ---------------------------------------------------------------------

def rounding_case() -> OptimizeRequest:
    """Xe đến 17:15, rời 20:00, cần 10 kWh ở 7 kW (khoảng 6 slot); tùy chọn làm tròn theo giờ."""
    return snapshot([car("A", 10, 1, 12, hourly_rounding=True)], slots=16)


@pytest.mark.parametrize("solver", [solve_milp, solve_lp, solve_master_lp, solve_llf])
def test_hourly_rounding_starts_on_the_hour_and_holds_port_at_most_one_slot(solver) -> None:
    p = normalize(rounding_case())
    sol = solver(p)
    report = validate_solution(p, sol, strict=True)
    assert report.ok, report.violations
    assert report.rounding_misses == []
    slots = sorted(t for (_, _, t) in sol.power)
    assert hour_slot(p, slots[0])
    assert -len(slots) % 4 <= 1
    assert energy(sol, "A") == pytest.approx(10, abs=1e-3)


def test_hourly_rounding_hold_slot_blocks_other_cars() -> None:
    """Slot xe làm tròn còn giữ cổng không được cấp cho xe khác ở cùng cổng."""
    req = snapshot([car("A", 5, 0, 16, hourly_rounding=True), car("B", 20, 0, 16)], slots=16)
    p = normalize(req)
    sol = solve_milp(p)
    assert validate_solution(p, sol, strict=True).ok


def test_hourly_rounding_explanation_tells_when_to_leave() -> None:
    result = evaluate(rounding_case(), solve_milp)
    assert "Khối làm tròn theo giờ 18:00-" in result.request_results[0].explanation
    assert "rời cổng trước" in result.request_results[0].explanation


# --- POST /ai/feasibility --------------------------------------------------------------------

def busy_cluster() -> OptimizeRequest:
    """S1 có một cổng, xe A đã xác nhận dùng hết 17:00–19:00; S2 cùng cụm còn trống."""
    stations = [
        {"station_id": "S1", "station_power_kw": 7, "open_time": at(0), "close_time": at(32), "ports": [port("P1")]},
        {"station_id": "S2", "station_power_kw": 7, "open_time": at(0), "close_time": at(32), "ports": [port("P2")]},
    ]
    return snapshot([car("A", 14, 0, 8, status="CONFIRMED", committed=14),
                     car("NEW", 7, 0, 8)], stations=stations, grid=14, slots=32)


def test_feasibility_new_car_only_uses_leftover_and_gets_alternatives() -> None:
    body = FeasibilityRequest(snapshot=busy_cluster(), request_id="NEW")
    result = check_feasibility(body)
    assert result.status == "NONE"
    assert result.requested.expected_kwh == 0
    assert result.commitments_kept
    assert 1 <= len(result.alternatives) <= 3
    kinds = {option.kind for option in result.alternatives}
    assert "OTHER_STATION" in kinds
    for option in result.alternatives:
        assert option.expected_kwh > result.requested.expected_kwh
    station = next(o for o in result.alternatives if o.kind == "OTHER_STATION")
    assert station.station_id == "S2" and station.shortfall_kwh == 0 and station.port_id == "P2"


def test_feasibility_full_when_capacity_is_left() -> None:
    req = snapshot([car("NEW", 3, 0, 8)], slots=16)
    result = check_feasibility(FeasibilityRequest(snapshot=req, request_id="NEW"))
    assert result.status == "FULL"
    assert result.alternatives == []
    assert result.requested.expected_kwh == pytest.approx(3)
    assert result.requested.expected_soc == pytest.approx(26)


def test_feasibility_endpoint_and_health() -> None:
    client = TestClient(app)
    body = {"snapshot": busy_cluster().model_dump(mode="json"), "request_id": "NEW", "max_alternatives": 2}
    response = client.post("/ai/feasibility", json=body)
    assert response.status_code == 200, response.text
    assert len(response.json()["alternatives"]) <= 2
    missing = client.post("/ai/feasibility", json={**body, "request_id": "X"})
    assert missing.status_code == 422
    assert "feasibility_time_budget_ms" in client.get("/health").json()
