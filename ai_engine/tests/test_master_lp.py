"""EV-N05: gán cổng cố định (LP_MPC), Master LP chia ngân sách trạm, giải trạm song song."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from random import Random
from time import perf_counter
from typing import Any

import pytest

from ai_engine import settings
from ai_engine.baselines import compute_kpi, solve_llf
from ai_engine.normalizer import NormProblem, Solution, normalize
from ai_engine.optimizer_milp import (_better, fix_ports, master_budgets, polish, solve_lp,
                                      solve_master_lp)
from ai_engine.schemas import Algorithm, OptimizeRequest, SolverStatus
from ai_engine.validator import validate_solution

T0 = datetime.fromisoformat("2026-11-18T17:00:00+07:00")
TOU = [("00:00", "04:00", 1600), ("04:00", "17:00", 2400), ("17:00", "20:00", 4000),
       ("20:00", "22:00", 2400), ("22:00", "24:00", 1600)]


def at(slot: int) -> str:
    return (T0 + timedelta(minutes=15 * slot)).isoformat()


def cluster(n: int, seed: int, stations: int = 3, grid: float = 30, slots: int = 48) -> NormProblem:
    """Cụm nhiều trạm, mỗi trạm 3 cổng liên tục 7,4 kW và trần 15 kW; trần cụm chặt hơn tổng trạm."""
    rng = Random(seed)
    station_rows = [{"station_id": f"S{s}", "station_power_kw": 15, "open_time": at(0), "close_time": at(slots),
                     "ports": [{"port_id": f"S{s}P{j}", "connector_type": "CCS2", "control_type": "CONTINUOUS",
                                "min_power_kw": 0, "max_power_kw": 7.4, "status": "ACTIVE"} for j in range(3)]}
                    for s in range(stations)]
    requests: list[dict[str, Any]] = []
    for i in range(n):
        a = rng.randrange(0, slots // 2)
        requests.append({"request_id": f"R{i:02d}", "station_id": f"S{rng.randrange(stations)}",
                         "connector_type": "CCS2", "vehicle_max_kw": 7.4, "arrival_time": at(a),
                         "departure_time": at(rng.randint(a + 4, slots)), "energy_needed_kwh": round(rng.uniform(3, 15), 2),
                         "energy_delivered_kwh": 0, "priority_weight": rng.choice([1, 1, 2]), "status": "PENDING"})
    data = {"cluster_id": "C", "input_version": 1, "snapshot_time": T0.isoformat(), "slot_minutes": 15,
            "horizon_slots": slots, "grid_limit_kw": grid, "time_budget_ms": 6000, "stations": station_rows,
            "tariffs": [{"start_time": a, "end_time": b, "price_vnd_kwh": v} for a, b, v in TOU], "requests": requests}
    return normalize(OptimizeRequest.model_validate(data))


def test_fix_ports_keeps_llf_port_and_gives_one_port_to_everyone() -> None:
    p = cluster(18, seed=1)
    seed = solve_llf(p)
    q = fix_ports(p, seed)
    for rid, r in q.requests.items():
        assert len(r.candidate_ports) == 1
        if rid in seed.assign:
            assert r.candidate_ports == (seed.assign[rid],)


def test_master_budgets_cover_llf_and_respect_caps() -> None:
    """Ngân sách mỗi trạm ≥ tải LLF của trạm, ≤ trần trạm, tổng ≤ trần cụm ở mọi slot."""
    p = cluster(24, seed=2)
    seed = solve_llf(p)
    budgets, used_lp = master_budgets(fix_ports(p, seed), seed, perf_counter() + 5)
    assert used_lp
    load: dict[tuple[str, int], float] = {}
    for (_, pid, t), kw in seed.power.items():
        key = (p.ports[pid].station_id, t)
        load[key] = load.get(key, 0.0) + kw
    for t in range(p.first_mutable_slot, p.T):
        assert sum(b[t] for b in budgets.values()) <= p.grid_limit_kw + 1e-9
        for sid, b in budgets.items():
            assert load.get((sid, t), 0.0) - 1e-9 <= b[t] <= p.stations[sid].station_power_kw + 1e-9


@pytest.mark.parametrize("seed", range(3))
def test_master_lp_never_worse_than_llf(seed: int) -> None:
    p = cluster(30, seed=seed)
    llf = solve_llf(p)
    sol = solve_master_lp(p)
    report = validate_solution(p, sol)
    assert report.ok and report.interruptions == 0 and compute_kpi(p, sol).cap_violations == 0
    assert (sol.algorithm, sol.status) in {(Algorithm.MASTER_LP, SolverStatus.FEASIBLE),
                                           (Algorithm.LLF, SolverStatus.FALLBACK)}
    assert not _better(p, llf, sol)


def test_master_lp_runs_stations_sequentially_with_one_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MASTER_LP_THREADS", 1)
    p = cluster(12, seed=5)
    assert validate_solution(p, solve_master_lp(p)).ok


def test_lp_mpc_uses_fixed_ports() -> None:
    p = cluster(10, seed=7, stations=1, grid=15)
    sol = solve_lp(p)
    assert sol.algorithm == Algorithm.LP_MPC or sol.status == SolverStatus.FALLBACK
    seed = solve_llf(p)
    for rid, pid in sol.assign.items():
        if rid in seed.assign:
            assert pid == seed.assign[rid]
    assert validate_solution(p, sol).ok


def test_per_slot_budget_is_respected_and_checked() -> None:
    """Trần riêng từng slot (ngân sách trạm) được LLF tuân thủ và Validator kiểm tra."""
    p = cluster(8, seed=3, stations=1, grid=15)
    tight = replace(p, grid_limit_by_slot=tuple(7.4 if t % 2 else 0.0 for t in range(p.T)))
    sol = solve_llf(tight)
    assert validate_solution(tight, sol).ok
    assert all(kw <= tight.grid_cap(t) + 1e-9 for (_, _, t), kw in sol.power.items())
    loose = solve_llf(p)
    if any(not t % 2 for _, _, t in loose.power):
        assert any(v.code == "GRID_CAP" for v in validate_solution(tight, loose).violations)


def test_polish_removes_solver_tolerance_without_relaxing_caps() -> None:
    """Vượt trần cỡ dung sai SCIP (1e-5 kW) được sửa bằng cách giảm công suất, Validator chấp nhận."""
    p = cluster(2, seed=4, stations=1, grid=7.4)
    r = next(iter(p.requests.values()))
    pid, t = r.candidate_ports[0], r.active_slots.start
    sol = Solution({r.request_id: pid}, {(r.request_id, pid, t): 7.4 + 1e-5}, SolverStatus.FEASIBLE,
                   Algorithm.MILP_MPC, {rid: x.remaining_kwh for rid, x in p.requests.items()})
    assert not validate_solution(p, sol).ok
    polish(p, sol, {})
    assert sol.power[r.request_id, pid, t] <= 7.4
    assert validate_solution(p, sol).ok
