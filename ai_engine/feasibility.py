"""Kiểm tra khả thi nhanh cho xe mới (EV-N06): xe mới chỉ dùng phần công suất còn dư.

Các xe đang có trong cụm được xếp bằng LLF (ưu tiên xe có cam kết kWh). Xe mới được đặt
vào phần trần trạm/cụm và cổng còn trống sau đó, nên không lấy điện của xe đã đặt trước.
Đây là ước lượng để trả lời ngay khi đặt lịch, không phải lịch chính thức.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import timedelta
from time import perf_counter

from .baselines import solve_llf
from .normalizer import STEP, NormProblem, NormRequest, hour_slot, normalize
from .schemas import (ChargingRequestIn, ControlType, FeasibilityOption, FeasibilityRequest,
                      FeasibilityResponse, OptimizeRequest)
from .settings import EPS_KW, EPS_KWH, FEASIBILITY_TIME_BUDGET_MS, is_leq, minimum_active_power, snap
from .validator import validate_solution

# Thứ tự ưu tiên khi hai phương án thiếu điện bằng nhau: ít thay đổi kế hoạch của người dùng trước.
SHIFTS = ((1, "SHIFT_TIME"), (-1, "SHIFT_TIME"), (2, "SHIFT_TIME"), (-2, "SHIFT_TIME"))
EXTENDS = (1, 2)


def _number(value: float) -> str:
    return f"{value:,.2f}".rstrip("0").rstrip(".").translate(str.maketrans(",.", ".,"))


@dataclass(slots=True)
class Leftover:
    """Phần trần cụm/trạm và cổng còn trống sau lịch của các xe hiện có."""
    grid: list[float]
    station: dict[str, list[float]]
    occupied: dict[str, list[tuple[int, int]]]

    @classmethod
    def build(cls, p: NormProblem, power: dict[tuple[str, str, int], float]) -> Leftover:
        grid = [p.grid_cap(t) for t in range(p.T)]
        station = {sid: [s.station_power_kw] * p.T for sid, s in p.stations.items()}
        first: dict[str, tuple[int, str]] = {}
        for (rid, pid, t), kw in power.items():
            grid[t] -= kw
            station[p.ports[pid].station_id][t] -= kw
            if rid not in first or t < first[rid][0]:
                first[rid] = (t, pid)
        occupied: dict[str, list[tuple[int, int]]] = defaultdict(list)
        # Quy ước LLF: xe giữ cổng từ đầu khối sạc (hoặc đầu cửa sổ nếu cổng đã khóa) tới giờ rời.
        for rid, r in p.requests.items():
            if r.locked_port_id:
                begin = max(p.first_mutable_slot, r.active_slots.start)
                occupied[r.locked_port_id].append((min(begin, first.get(rid, (begin,))[0]), r.departure_slot))
            elif rid in first:
                occupied[first[rid][1]].append((first[rid][0], r.departure_slot))
        for intervals in occupied.values():
            intervals.sort()
        return cls(grid, station, occupied)

    def port_free(self, port: str, a: int, b: int) -> bool:
        return all(stop <= a or start >= b for start, stop in self.occupied.get(port, ()))


@dataclass(slots=True)
class Placement:
    port: str | None
    profile: list[tuple[int, float]]
    energy: float
    cost: float


def place(p: NormProblem, left: Leftover, r: NormRequest) -> Placement:
    """Khối sạc liền tốt nhất cho một xe trong phần dư: nhiều kWh nhất, rồi rẻ nhất, rồi sớm nhất."""
    best = Placement(None, [], 0.0, 0.0)
    if not r.candidate_ports or r.port_lost:
        return best
    dt = p.dt
    stop = min(r.departure_slot, p.T)
    local = left.station[r.station_id]
    for port in r.candidate_ports:
        spec = p.ports[port]
        on_off = spec.control_type == ControlType.ON_OFF_SWITCH
        floor = spec.max_power_kw if on_off else minimum_active_power(spec.min_power_kw, spec.max_power_kw)
        for s in r.active_slots:
            if s < p.first_mutable_slot or s >= stop:
                continue
            if r.hourly_rounding and not hour_slot(p, s):
                continue
            if min(local[s], left.grid[s]) + EPS_KW < floor or not left.port_free(port, s, r.departure_slot):
                continue
            need, cost, profile, t = r.remaining_kwh, 0.0, [], s
            while t < stop and t in r.active_slots and not is_leq(need, 0):
                cap = min(local[t], left.grid[t], need / dt, r.vehicle_max_kw, spec.max_power_kw)
                if is_leq(cap, 0, EPS_KW) or not is_leq(floor, cap, EPS_KW):
                    break
                kw = spec.max_power_kw if on_off else max(floor, cap)
                if on_off and not is_leq(kw * dt, need, EPS_KWH):
                    break  # Cổng bật/tắt không cấp quá nhu cầu còn lại.
                profile.append((t, kw))
                cost += kw * dt * p.price[t]
                need = max(0.0, need - kw * dt)
                t += 1
            energy = r.remaining_kwh - need
            if energy > best.energy + EPS_KWH or (is_leq(best.energy, energy) and profile
                                                    and cost < best.cost - 1e-6):
                best = Placement(port, profile, energy, cost)
    return best


def _variants(body: FeasibilityRequest, target: ChargingRequestIn) -> list[tuple[str, int, ChargingRequestIn]]:
    """Phương án ứng viên kèm mức thay đổi: dời giờ, kéo dài giờ rời, trạm khác cùng cụm và đầu nối."""
    snap_req = body.snapshot
    t0 = snap_req.snapshot_time.replace(minute=snap_req.snapshot_time.minute // 15 * 15, second=0, microsecond=0)
    horizon_end = t0 + snap_req.horizon_slots * STEP
    hour = timedelta(hours=1)
    out: list[tuple[str, int, ChargingRequestIn]] = []
    for hours in EXTENDS:
        departure = target.departure_time + hours * hour
        if departure <= horizon_end:
            out.append(("EXTEND_DEPARTURE", hours, target.model_copy(update={"departure_time": departure})))
    for hours, kind in SHIFTS:
        arrival = target.arrival_time + hours * hour
        departure = target.departure_time + hours * hour
        if arrival >= t0 and departure <= horizon_end:
            out.append((kind, abs(hours), target.model_copy(update={"arrival_time": arrival,
                                                                    "departure_time": departure})))
    for station in snap_req.stations:
        if station.station_id == target.station_id:
            continue
        if any(port.status == "ACTIVE" and port.connector_type == target.connector_type for port in station.ports):
            out.append(("OTHER_STATION", 2, target.model_copy(update={"station_id": station.station_id,
                                                                     "locked_port_id": None})))
    return out


def _norm_single(snapshot: OptimizeRequest, request: ChargingRequestIn) -> NormRequest | None:
    """Chuẩn hóa riêng một xe với cùng mốc thời gian, trạm và giá của snapshot."""
    alone = snapshot.model_copy(update={"requests": [request], "previous_schedule": []})
    return normalize(alone).requests.get(request.request_id)


def _option(p: NormProblem, kind: str, src: ChargingRequestIn, r: NormRequest | None,
            placed: Placement) -> FeasibilityOption:
    need = r.remaining_kwh if r else 0.0
    energy = snap(placed.energy)
    missing = snap(max(0.0, need - energy))
    soc = None
    if src.current_soc_pct is not None and src.battery_capacity_kwh:
        soc = min(100.0, src.current_soc_pct + 100 * energy * (src.eta or 1.0) / src.battery_capacity_kwh)
    start = end = None
    if placed.profile:
        start = p.t0_time + placed.profile[0][0] * STEP
        end = p.t0_time + (placed.profile[-1][0] + 1) * STEP
    if placed.profile:
        text = (f"Cổng {placed.port} cấp {_number(energy)} kWh trong {start:%H:%M}-{end:%H:%M}")
        text += ", đủ nhu cầu." if not missing else f", còn thiếu {_number(missing)} kWh."
    elif r is None or not r.active_slots:
        text = "Không có slot 15 phút trọn vẹn trong giờ đỗ và giờ mở cửa."
    elif not r.candidate_ports:
        text = "Trạm không có cổng hoạt động cùng đầu nối."
    else:
        text = "Không còn cổng hoặc công suất trạm/cụm trống trong giờ đỗ sau khi giữ lịch các xe đã đặt."
    prefix = {
        "AS_REQUESTED": "",
        "SHIFT_TIME": f"Dời sang {src.arrival_time:%H:%M}-{src.departure_time:%H:%M}: ",
        "EXTEND_DEPARTURE": f"Ở lại tới {src.departure_time:%H:%M}: ",
        "OTHER_STATION": f"Sạc ở trạm {src.station_id} cùng cụm: ",
    }[kind]
    return FeasibilityOption(kind=kind, station_id=src.station_id, arrival_time=src.arrival_time,
                             departure_time=src.departure_time, expected_kwh=energy, shortfall_kwh=missing,
                             expected_soc=soc, estimated_cost_vnd=placed.cost, port_id=placed.port,
                             slot_start=start, slot_end=end, explanation=prefix + text)


def check_feasibility(body: FeasibilityRequest) -> FeasibilityResponse:
    """LLF cho các xe hiện có, đặt xe mới vào phần dư, rồi thử 2–3 phương án khác nếu chưa đủ."""
    start = perf_counter()
    snapshot = body.snapshot
    target = next(r for r in snapshot.requests if r.request_id == body.request_id)
    others = snapshot.model_copy(update={"requests": [r for r in snapshot.requests if r.request_id != body.request_id]})
    base = normalize(others)
    budget = max(1, min(snapshot.time_budget_ms, FEASIBILITY_TIME_BUDGET_MS))
    sol = solve_llf(replace(base, time_budget_ms=budget))
    kept = not validate_solution(base, sol).commitment_breaches
    left = Leftover.build(base, sol.power)
    r = _norm_single(snapshot, target)
    placed = place(base, left, r) if r else Placement(None, [], 0.0, 0.0)
    requested = _option(base, "AS_REQUESTED", target, r, placed)
    need = r.remaining_kwh if r else 0.0
    alternatives: list[FeasibilityOption] = []
    if body.max_alternatives and requested.shortfall_kwh > EPS_KWH:
        scored = []
        for order, (kind, change, variant) in enumerate(_variants(body, target)):
            norm = _norm_single(snapshot, variant)
            if norm is None:
                continue
            spot = place(base, left, norm)
            if spot.energy > placed.energy + EPS_KWH:
                option = _option(base, kind, variant, norm, spot)
                scored.append(((option.shortfall_kwh, change, option.estimated_cost_vnd, order), option))
        scored.sort(key=lambda item: item[0])
        kinds: set[str] = set()
        for _, option in scored:  # Mỗi loại một phương án trước, rồi lấp bằng phương án tốt tiếp theo.
            if option.kind not in kinds and len(alternatives) < body.max_alternatives:
                alternatives.append(option)
                kinds.add(option.kind)
        for _, option in scored:
            if len(alternatives) >= body.max_alternatives:
                break
            if option not in alternatives:
                alternatives.append(option)
    status = ("FULL" if requested.shortfall_kwh <= EPS_KWH else
              "NONE" if requested.expected_kwh <= EPS_KWH else "PARTIAL")
    return FeasibilityResponse(request_id=body.request_id, status=status, energy_needed_kwh=snap(need),
                               requested=requested, alternatives=alternatives, commitments_kept=kept,
                               solve_ms=(perf_counter() - start) * 1000)
