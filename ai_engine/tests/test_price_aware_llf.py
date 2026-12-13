"""EV-N04: LLF xét giá điện, giữ sạc liền mạch và không thiếu điện hơn LLF theo thời gian."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from random import Random
from typing import Any

import pytest

from ai_engine import settings
from ai_engine.baselines import _allocate, compute_kpi, solve_llf
from ai_engine.normalizer import NormProblem, Solution, normalize
from ai_engine.optimizer_milp import solve_milp, time_groups
from ai_engine.schemas import Algorithm, OptimizeRequest
from ai_engine.validator import validate_solution

T0 = datetime.fromisoformat("2026-11-18T17:00:00+07:00")
# Biểu giá mẫu EVN trong CLAUDE.md (đ/kWh, ngày thường).
TOU = [("00:00", "04:00", 1600), ("04:00", "09:30", 2400), ("09:30", "11:30", 4000),
       ("11:30", "17:00", 2400), ("17:00", "20:00", 4000), ("20:00", "22:00", 2400),
       ("22:00", "24:00", 1600)]


def at(slot: int) -> str:
    return (T0 + timedelta(minutes=15 * slot)).isoformat()


def snapshot(requests: list[dict[str, Any]], *, slots: int = 64, grid: float = 40,
             station_kw: float = 22, ports: int = 4, port_kw: float = 7.4,
             control: str = "CONTINUOUS", tariffs: list | None = None) -> dict[str, Any]:
    """Một trạm, các cổng giống nhau, horizon 17:00 → 09:00 hôm sau theo mặc định."""
    return {
        "cluster_id": "C1", "input_version": 1, "snapshot_time": T0.isoformat(), "slot_minutes": 15,
        "horizon_slots": slots, "grid_limit_kw": grid, "time_budget_ms": 5000,
        "stations": [{"station_id": "S1", "station_power_kw": station_kw,
                      "open_time": T0.isoformat(), "close_time": at(slots),
                      "ports": [{"port_id": f"P{i}", "connector_type": "CCS2", "control_type": control,
                                 "min_power_kw": port_kw if control == "ON_OFF_SWITCH" else 0,
                                 "max_power_kw": port_kw, "status": "ACTIVE"} for i in range(ports)]}],
        "tariffs": tariffs if tariffs is not None else [
            {"start_time": a, "end_time": b, "price_vnd_kwh": price} for a, b, price in TOU],
        "requests": requests,
    }


def request(rid: str, arrival: int, departure: int, kwh: float, **extra: Any) -> dict[str, Any]:
    return {"request_id": rid, "station_id": "S1", "connector_type": "CCS2", "vehicle_max_kw": 7.4,
            "arrival_time": at(arrival), "departure_time": at(departure), "energy_needed_kwh": kwh,
            "energy_delivered_kwh": 0, "priority_weight": 1, "status": "PENDING", **extra}


def problem(data: dict[str, Any]) -> NormProblem:
    return normalize(OptimizeRequest.model_validate(data))


def overnight(n: int, seed: int) -> NormProblem:
    """Xe về 17:00–21:00, rời 05:30–08:00, nhu cầu 5–20 kWh; trần cụm vừa đủ để có tranh chấp."""
    rng = Random(seed)
    requests = [request(f"R{i:03d}", rng.randrange(0, 16), rng.randrange(50, 61),
                        round(rng.uniform(5, 20), 2)) for i in range(n)]
    return problem(snapshot(requests, ports=max(4, n // 3), station_kw=60, grid=40))


def weighted_shortfall(p: NormProblem, sol: Solution) -> float:
    return sum(p.requests[rid].priority_weight * kwh for rid, kwh in sol.shortfall.items() if rid in p.requests)


def blocks(sol: Solution) -> dict[str, list[int]]:
    slots: dict[str, list[int]] = defaultdict(list)
    for rid, _, t in sol.power:
        slots[rid].append(t)
    return {rid: sorted(ts) for rid, ts in slots.items()}


def test_overnight_cheaper_than_time_greedy_llf() -> None:
    """Kịch bản qua đêm: LLF mới rẻ hơn LLF theo thời gian, không thiếu điện hơn, 0 vi phạm, 0 ngắt quãng."""
    p = overnight(24, seed=42)
    greedy, new = _allocate(p, Algorithm.LLF), solve_llf(p)
    report = validate_solution(p, new)
    assert report.ok and report.interruptions == 0
    old_kpi, new_kpi = compute_kpi(p, greedy), compute_kpi(p, new)
    assert new_kpi.cap_violations == 0
    assert weighted_shortfall(p, new) <= weighted_shortfall(p, greedy) + 1e-6
    assert new_kpi.total_cost_vnd < 0.9 * old_kpi.total_cost_vnd
    assert set(new.stage_ms) == {"llf_greedy", "llf_price_shift"}


@pytest.mark.parametrize("seed", range(8))
def test_random_load_never_more_shortfall(seed: int) -> None:
    """Tải ngẫu nhiên có tranh cổng và trần: thiếu điện có trọng số không tăng, cùng mức thì không đắt hơn."""
    rng = Random(seed)
    requests = []
    for i in range(rng.randint(5, 30)):
        a = rng.randrange(0, 40)
        requests.append(request(f"R{i}", a, rng.randint(a + 1, 64), round(rng.uniform(1, 25), 2),
                                priority_weight=rng.choice([1, 1, 2])))
    control = rng.choice(["CONTINUOUS", "ON_OFF_SWITCH"])
    p = problem(snapshot(requests, ports=rng.randint(1, 5), grid=rng.choice([7.4, 15, 30]),
                         station_kw=rng.choice([7.4, 15, 22]), control=control))
    greedy, new = _allocate(p, Algorithm.LLF), solve_llf(p)
    report = validate_solution(p, new)
    assert report.ok and report.interruptions == 0 and compute_kpi(p, new).cap_violations == 0
    old_short, new_short = weighted_shortfall(p, greedy), weighted_shortfall(p, new)
    assert new_short <= old_short + 1e-6
    if new_short >= old_short - 1e-6:
        assert compute_kpi(p, new).total_cost_vnd <= compute_kpi(p, greedy).total_cost_vnd + 1e-6


def test_delays_only_while_still_meeting_departure() -> None:
    """Xe cần 3 giờ, rời 23:00: bắt đầu muộn nhất lúc 20:00 để né giờ cao điểm mà vẫn đủ điện."""
    p = problem(snapshot([request("A", 0, 24, 7.4 * 3)], ports=1))
    sol = solve_llf(p)
    assert sol.shortfall["A"] == pytest.approx(0)
    assert blocks(sol)["A"] == list(range(12, 24))  # 20:00 → 23:00, liền mạch


def test_flat_price_keeps_time_greedy_schedule() -> None:
    """Giá phẳng thì không có lý do dời khối: giữ nguyên lịch LLF theo thời gian."""
    flat = [{"start_time": "00:00", "end_time": "24:00", "price_vnd_kwh": 2000}]
    p = problem(snapshot([request(f"R{i}", i, 60, 10) for i in range(6)], ports=3, tariffs=flat))
    assert solve_llf(p).power == _allocate(p, Algorithm.LLF).power


def test_priority_weight_wins_contested_port() -> None:
    """Một cổng, hai xe cùng cửa sổ: xe priority cao được phục vụ dù còn nhiều slack hơn."""
    p = problem(snapshot([request("LOW", 0, 8, 10, priority_weight=1),
                          request("HIGH", 0, 8, 4, priority_weight=3)], ports=1))
    sol = solve_llf(p)
    assert set(sol.assign) == {"HIGH"}
    assert sol.shortfall["HIGH"] == pytest.approx(0)


def test_running_vehicle_is_not_moved_to_cheaper_slot() -> None:
    """Xe đang sạc phải sạc tiếp ngay slot đầu, không bị dời sang giờ rẻ (tránh ngắt quãng)."""
    data = snapshot([request("A", -1, 40, 10, status="CHARGING", locked_port_id="P0")], ports=1)
    data["previous_schedule"] = [{"request_id": "A", "port_id": "P0", "slot_start": at(-1), "power_kw": 7.4}]
    p = problem(data)
    sol = solve_llf(p)
    assert blocks(sol)["A"][0] == p.first_mutable_slot
    assert validate_solution(p, sol).interruptions == 0


def test_milp_time_aggregation_keeps_power_constant_per_block(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gộp khối 60 phút sau 1 giờ đầu: công suất bằng nhau trong mỗi khối, lịch vẫn theo slot 15 phút."""
    monkeypatch.setattr(settings, "MPC_BLOCK_MINUTES", 60)
    monkeypatch.setattr(settings, "MPC_FINE_HOURS", 1)
    p = problem(snapshot([request("A", 1, 20, 9), request("B", 2, 22, 6)], slots=24, ports=2))
    block, coarse_from = time_groups(p)
    assert (block, coarse_from) == (4, p.first_mutable_slot + 4)
    sol = solve_milp(p, time_budget_ms=8000)
    assert sol.algorithm == "MILP_MPC"
    report = validate_solution(p, sol)
    assert report.ok and report.interruptions == 0
    by_block: dict[tuple[str, int], set[float]] = defaultdict(set)
    for (rid, _, t), kw in sol.power.items():
        if t >= coarse_from:
            by_block[rid, (t - coarse_from) // block].add(round(kw, 6))
    assert by_block and all(len(levels) == 1 for levels in by_block.values())
    assert sum(sol.shortfall.values()) == pytest.approx(0, abs=1e-6)


class _PresolvingModel:
    """Giả lập SCIP bị ngắt bằng đồng hồ khi chưa có nghiệm (vẫn đang presolve)."""
    ABNORMAL, NOT_SOLVED = 4, 6

    def __init__(self) -> None:
        from threading import Event
        self.stopped = Event()

    def SetTimeLimit(self, ms: int) -> None:
        pass

    def InterruptSolve(self) -> None:
        self.stopped.set()

    def Solve(self) -> int:
        self.stopped.wait(5)
        return self.ABNORMAL


def test_windows_interrupt_without_solution_is_time_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Trên Windows, ABNORMAL do bị ngắt giờ là hết ngân sách, không phải lỗi solver."""
    from ai_engine import optimizer_milp
    monkeypatch.setattr(optimizer_milp.sys, "platform", "win32")
    model = _PresolvingModel()
    assert optimizer_milp._solve_stage(model, 20, lp=False) == model.NOT_SOLVED
