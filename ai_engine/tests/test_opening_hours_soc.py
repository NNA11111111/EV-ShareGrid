"""EV-N01: giờ mở cửa lặp theo ngày trong horizon và SOC dự kiến có hiệu suất sạc."""

from typing import Any

import pytest
from pydantic import ValidationError

from ai_engine.normalizer import SlotSet, normalize
from ai_engine.schemas import OptimizeRequest
from ai_engine.service import ENGINES, evaluate


def snapshot(station_hours: dict[str, Any], requests: list[dict[str, Any]], slots: int = 48) -> dict[str, Any]:
    """Cụm một trạm 22 kW, một cổng CCS2 liên tục 11 kW, giá đều 2.000 đ/kWh."""
    return {
        "cluster_id": "C1", "input_version": 1, "snapshot_time": "2026-11-18T20:00:00+07:00",
        "slot_minutes": 15, "horizon_slots": slots, "grid_limit_kw": 50, "time_budget_ms": 3000,
        "stations": [{
            "station_id": "S1", "station_power_kw": 22, **station_hours,
            "ports": [{"port_id": "P1", "connector_type": "CCS2", "control_type": "CONTINUOUS",
                       "min_power_kw": 0, "max_power_kw": 11, "status": "ACTIVE"}],
        }],
        "tariffs": [{"start_time": "00:00", "end_time": "24:00", "price_vnd_kwh": 2000}],
        "requests": requests,
    }


def request(rid: str, arrival: str, departure: str, kwh: float, **extra: Any) -> dict[str, Any]:
    return {"request_id": rid, "station_id": "S1", "connector_type": "CCS2", "vehicle_max_kw": 11,
            "arrival_time": arrival, "departure_time": departure, "energy_needed_kwh": kwh,
            "energy_delivered_kwh": 0, "priority_weight": 1, "status": "PENDING", **extra}


# Trạm mở 06:00-22:00 hằng ngày; horizon 20:00 -> 08:00 hôm sau gồm hai khoảng mở.
DAILY = {"open_intervals": [
    {"start_time": "2026-11-18T20:00:00+07:00", "end_time": "2026-11-18T22:00:00+07:00"},
    {"start_time": "2026-11-19T06:00:00+07:00", "end_time": "2026-11-19T08:00:00+07:00"},
]}


def test_open_intervals_become_gapped_slots() -> None:
    p = normalize(OptimizeRequest.model_validate(snapshot(DAILY, [
        request("R1", "2026-11-18T20:00:00+07:00", "2026-11-19T08:00:00+07:00", 30)])))
    opened = p.stations["S1"].open_slots
    assert isinstance(opened, SlotSet)
    assert list(opened) == [*range(0, 8), *range(40, 48)]
    assert p.requests["R1"].active_slots == opened


@pytest.mark.parametrize("algorithm", sorted(set(ENGINES) - {"ASAP"}))
def test_schedule_never_uses_closed_hours(algorithm: str) -> None:
    """Không xếp slot nào trong 22:00-06:00; sạc liền mạch nên một khối chỉ nằm trong một khoảng mở."""
    req = OptimizeRequest.model_validate(snapshot(DAILY, [
        request("R1", "2026-11-18T20:00:00+07:00", "2026-11-19T08:00:00+07:00", 30),
        request("R2", "2026-11-18T21:00:00+07:00", "2026-11-19T07:00:00+07:00", 2)]))
    out = evaluate(req, ENGINES[algorithm])
    assert out.status != "ERROR"
    assert out.kpi.cap_violations == 0 and out.kpi.interruptions == 0
    for item in out.schedules:
        assert item.slot_start.hour in (20, 21, 6, 7), item.slot_start
    r1 = next(r for r in out.request_results if r.request_id == "R1")
    # Một khoảng mở dài 2 h với cổng 11 kW cấp tối đa 22 kWh; phần còn lại là thiếu.
    assert r1.allocated_kwh <= 22 + 1e-6
    assert r1.shortfall_kwh == pytest.approx(30 - r1.allocated_kwh, abs=1e-6)


def test_station_closed_for_whole_horizon_gives_shortfall_not_error() -> None:
    req = OptimizeRequest.model_validate(snapshot({"open_intervals": []}, [
        request("R1", "2026-11-18T20:00:00+07:00", "2026-11-19T08:00:00+07:00", 5)]))
    out = evaluate(req, ENGINES["MILP_MPC"])
    assert out.status != "ERROR" and not out.schedules
    result, = out.request_results
    assert result.shortfall_kwh == 5 and "giờ mở cửa" in result.explanation


@pytest.mark.parametrize("hours, message", [
    ({}, "open_intervals"),
    ({**DAILY, "open_time": "2026-11-18T20:00:00+07:00", "close_time": "2026-11-18T22:00:00+07:00"},
     "đồng thời"),
    ({"open_intervals": [
        {"start_time": "2026-11-18T20:00:00+07:00", "end_time": "2026-11-18T22:00:00+07:00"},
        {"start_time": "2026-11-18T21:00:00+07:00", "end_time": "2026-11-18T23:00:00+07:00"}]},
     "chồng lấn"),
    ({"open_intervals": [
        {"start_time": "2026-11-18T22:00:00+07:00", "end_time": "2026-11-18T22:00:00+07:00"}]}, "end_time"),
])
def test_invalid_opening_hours_are_rejected(hours: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        OptimizeRequest.model_validate(snapshot(hours, []))


ALL_DAY = {"open_time": "2026-11-18T20:00:00+07:00", "close_time": "2026-11-19T08:00:00+07:00"}


@pytest.mark.parametrize("algorithm", ["LLF", "MILP_MPC"])
def test_expected_soc_reaches_target_with_eta(algorithm: str) -> None:
    """Mục tiêu 80% từ 20%, pin 60 kWh, eta 0,9 -> cần 40 kWh lưới; đủ điện thì SOC dự kiến 80%."""
    needed = (80 - 20) / 100 * 60 / 0.9
    req = OptimizeRequest.model_validate(snapshot(ALL_DAY, [request(
        "R1", "2026-11-18T20:00:00+07:00", "2026-11-19T08:00:00+07:00", needed,
        battery_capacity_kwh=60, current_soc_pct=20, eta=0.9)]))
    result, = evaluate(req, ENGINES[algorithm]).request_results
    assert result.shortfall_kwh == pytest.approx(0, abs=1e-6)
    assert result.expected_soc == pytest.approx(80, abs=1e-6)


def test_expected_soc_counts_energy_already_delivered_via_current_soc() -> None:
    """Xe đang sạc: current_soc_pct đã gồm điện nạp trước snapshot, chỉ cộng phần cấp thêm."""
    needed = (80 - 20) / 100 * 60 / 0.9  # 40 kWh
    req = OptimizeRequest.model_validate(snapshot(ALL_DAY, [request(
        "R1", "2026-11-18T19:00:00+07:00", "2026-11-19T08:00:00+07:00", needed,
        energy_delivered_kwh=10, battery_capacity_kwh=60, current_soc_pct=35, eta=0.9)]))
    result, = evaluate(req, ENGINES["LLF"]).request_results
    assert result.allocated_kwh == pytest.approx(30, abs=1e-6)
    assert result.expected_soc == pytest.approx(80, abs=1e-6)


def test_eta_must_be_a_fraction() -> None:
    for eta in (0, 1.2):
        with pytest.raises(ValidationError, match="eta"):
            OptimizeRequest.model_validate(snapshot(ALL_DAY, [request(
                "R1", "2026-11-18T20:00:00+07:00", "2026-11-19T08:00:00+07:00", 5, eta=eta)]))


def test_slotset_behaves_like_range_for_solvers() -> None:
    s = SlotSet([5, 1, 2, 9])
    assert (s.start, s.stop, len(s), 9 in s, 3 in s, bool(SlotSet([]))) == (1, 10, 4, True, False, False)
    assert s == SlotSet([1, 2, 5, 9]) and SlotSet([3, 4]) == range(3, 5)
