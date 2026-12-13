"""Năm chính sách lập lịch theo slot (LLF có bước dời khối theo giá) và các chỉ số so sánh nghiệm."""

from __future__ import annotations

from bisect import bisect_left, insort
from dataclasses import replace
from collections import Counter, defaultdict
from math import ceil, fsum, inf
from time import perf_counter
from typing import Callable

from .normalizer import NormProblem, NormRequest, Slots, Solution, hour_slot
from .settings import (EPS_KW, EPS_KWH, HOURLY_BLOCK_SLOTS, HOURLY_HOLD_SLOTS, is_leq,
                       minimum_active_power, snap)
from .schemas import Algorithm, ControlType, KPI, SolverStatus


def _fill(bounds: list[tuple[float, float]], budget: float) -> list[float]:
    """Nâng mực công suất chung giữa các mức sàn và trần đã nhận."""
    maxima = [hi for _, hi in bounds]
    if is_leq(sum(maxima), budget, EPS_KW):
        return maxima
    # Tại mỗi điểm gãy, số xe còn có thể tăng công suất thay đổi.
    events = sorted((level, change) for lo, hi in bounds
                    for level, change in ((lo, 1), (hi, -1)))
    left = max(0.0, budget - sum(lo for lo, _ in bounds))
    level = 0.0
    slope = 0
    for point, change in events:
        step = (point - level) * slope
        if slope and is_leq(left, step, EPS_KW):
            level += min(left, step) / slope
            break
        left -= step
        level = point
        slope += change
    return [min(hi, max(lo, level)) for lo, hi in bounds]


def _allocate(p: NormProblem, algorithm: Algorithm, reserve: frozenset[str] = frozenset()) -> Solution:
    """Giữ cổng đến hết khoảng đỗ, phân bổ điện theo chính sách đã chọn.

    reserve: xe có cam kết được giữ chỗ một cổng suốt cửa sổ trước khi xếp (chỉ LLF).
    """
    end = perf_counter() + p.time_budget_ms / 1000
    sol = Solution({}, {}, SolverStatus.FEASIBLE, algorithm)
    last_on = dict(p.prior_on_slot)
    for (rid, _, t), kw in p.previous_schedule.items():
        if t < p.first_mutable_slot and not is_leq(kw, 0, EPS_KW):
            last_on[rid] = t

    def check() -> None:
        """Dừng tại điểm an toàn và giữ mọi dòng lịch đã ghi."""
        if perf_counter() >= end:
            raise TimeoutError

    remaining: dict[str, float] = {}
    try:
        equal = algorithm == Algorithm.EQUAL_SHARE
        asap = algorithm == Algorithm.ASAP
        groups: dict[int, tuple[str, ...]] = {}
        counts: Counter[int] = Counter()
        locks: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
        available: list[NormRequest] = []
        deadlines: dict[str, float] = {}
        for r in p.requests.values():
            check()
            if not r.active_slots or not r.candidate_ports or r.port_lost:
                continue
            begin = max(p.first_mutable_slot, r.active_slots.start)
            if begin >= r.active_slots.stop:
                continue
            available.append(r)
            remaining[r.request_id] = r.remaining_kwh
            deadlines[r.request_id] = (r.departure_time - p.t0_time).total_seconds() / 3600
            group = id(r.candidate_ports)
            groups[group] = r.candidate_ports
            counts[group] += 1
            if r.locked_port_id:
                locks[r.locked_port_id].append((begin, r.departure_slot, r.request_id))

        if algorithm == Algorithm.LLF and reserve:
            # Giữ chỗ cổng cho xe có cam kết kWh (EV-N06) như một khóa: xe đến sau không bị xe khác
            # chiếm cổng tới giờ rời. Xếp theo giờ bắt đầu, mỗi xe một cổng còn trống suốt cửa sổ.
            taken_until: dict[str, list[tuple[int, int]]] = {
                port: [(begin, stop) for begin, stop, _ in intervals] for port, intervals in locks.items()}
            promised = sorted((r for r in available if r.request_id in reserve and not r.locked_port_id),
                              key=lambda r: (max(p.first_mutable_slot, r.active_slots.start),
                                             r.departure_slot, r.request_id))
            for r in promised:
                check()
                begin = max(p.first_mutable_slot, r.active_slots.start)
                for port in sorted(r.candidate_ports, key=lambda j: (len(taken_until.get(j, ())), j)):
                    if all(stop <= begin or start >= r.departure_slot for start, stop in taken_until.get(port, ())):
                        taken_until.setdefault(port, []).append((begin, r.departure_slot))
                        locks[port].append((begin, r.departure_slot, r.request_id))
                        break

        # Chặn cả các khóa tương lai trước khi chọn cổng cho xe mới.
        lock_starts: dict[str, list[int]] = defaultdict(list)
        lock_ends: dict[str, list[int]] = defaultdict(list)
        blocked: set[str] = set()
        for port, intervals in locks.items():
            last = -1
            for begin, stop, rid in sorted(intervals):
                check()
                if begin < last:
                    blocked.add(rid)
                    # Hai khóa vật lý xung đột: giữ vùng tranh chấp cho xe đã khóa.
                else:
                    sol.assign[rid] = port
                last = max(last, stop)
                lock_starts[port].append(begin)
                lock_ends[port].append(last)

        demand: Counter[str] = Counter()
        for group, ids in groups.items():
            for port in ids:
                check()
                demand[port] += counts[group]
        ranked = {g: sorted(ids, key=lambda port: (demand[port], port)) for g, ids in groups.items()}
        busy_until: dict[str, int] = {}
        if algorithm == Algorithm.LLF:
            arrivals = {r.request_id: r.arrival_time for r in available}
            departures = {r.request_id: r.departure_time for r in available}
            priorities = {r.request_id: r.priority_weight for r in available}
        if algorithm == Algorithm.FCFS:
            available.sort(key=lambda r: (r.arrival_time, r.request_id))
        elif algorithm == Algorithm.EDF:
            available.sort(key=lambda r: (r.departure_time, r.request_id))
        else:
            available.sort(key=lambda r: r.request_id)

        def record(r: NormRequest, port: str, t: int, kw: float) -> None:
            """Ghi một lần cấp điện và khóa cổng đến lúc xe rời đi."""
            rid = r.request_id
            sol.assign[rid] = port
            busy_until[port] = r.departure_slot
            sol.power[rid, port, t] = kw
            last_on[rid] = t
            remaining[rid] = max(0.0, remaining[rid] - kw * p.dt)

        for t in range(p.first_mutable_slot, p.T):
            check()
            active = []
            for r in available:
                check()
                rid = r.request_id
                if (t in r.active_slots and rid not in blocked and last_on.get(rid, t - 1) == t - 1
                        and not is_leq(remaining[rid], 0)
                        and (rid in last_on or not r.hourly_rounding or hour_slot(p, t))):
                    active.append(r)
            if algorithm == Algorithm.LLF:
                # Xe đang sạc trước, rồi xe còn thiếu so với kWh đã cam kết, rồi priority giảm dần
                # → slack → deadline → giờ đến → mã. Trừ t*dt giống nhau cho mọi xe nên thứ tự
                # slack được bảo toàn.
                active.sort(key=lambda r: (r.request_id not in last_on,
                            r.commit_kwh - (r.remaining_kwh - remaining[r.request_id]) <= EPS_KWH,
                            -priorities[r.request_id],
                            deadlines[r.request_id] - remaining[r.request_id] / r.feasible_max_kw,
                            departures[r.request_id], arrivals[r.request_id], r.request_id))
            grid = inf if asap else p.grid_cap(t)
            station_left: dict[str, float] = {}
            reserved: dict[str, float] = {}
            station_reserved: Counter[str] = Counter()
            grid_reserved = 0.0
            if algorithm == Algorithm.LLF:
                # Giữ mức sàn cho các xe đang sạc trước khi dồn phần dư cho xe ưu tiên hơn.
                for r in active:
                    rid = r.request_id
                    if rid not in last_on:
                        break
                    spec = p.ports[sol.assign[rid]]
                    floor = (spec.max_power_kw if spec.control_type == ControlType.ON_OFF_SWITCH
                             else minimum_active_power(spec.min_power_kw, spec.max_power_kw))
                    capacity = min(grid - grid_reserved,
                                   p.stations[r.station_id].station_power_kw - station_reserved[r.station_id],
                                   remaining[rid] / p.dt, r.vehicle_max_kw)
                    if is_leq(floor, capacity, EPS_KW):
                        reserved[rid] = floor
                        grid_reserved += floor
                        station_reserved[r.station_id] += floor
            pending: dict[str, list[tuple[NormRequest, str, float, float]]] = defaultdict(list)
            taken: set[str] = set()
            # Các xe cùng nhóm chia sẻ danh sách cổng còn rảnh tại slot này.
            free: dict[int, dict[str, None]] = {}
            for r in active:
                check()
                sid, rid = r.station_id, r.request_id
                floor = reserved.get(rid, 0.0)
                grid_reserved -= floor
                station_reserved[sid] -= floor
                local = station_left.get(sid, inf if asap else p.stations[sid].station_power_kw)
                cap = min(local - station_reserved[sid], grid - grid_reserved,
                          remaining[rid] / p.dt, r.vehicle_max_kw)
                if is_leq(cap, 0, EPS_KW):
                    continue
                fixed = sol.assign.get(rid)
                group = id(r.candidate_ports)
                if fixed:
                    options = (fixed,)
                else:
                    if group not in free:
                        free[group] = {port: None for port in ranked[group]
                                       if busy_until.get(port, 0) <= t and port not in taken}
                    options = free[group]
                for port in options:
                    check()
                    if port in taken:
                        continue
                    if not fixed:
                        if busy_until.get(port, 0) > t:
                            continue
                        if port in locks:
                            j = bisect_left(lock_starts[port], r.departure_slot) - 1
                            if j >= 0 and lock_ends[port][j] > t:
                                continue
                    spec = p.ports[port]
                    hi = min(cap, spec.max_power_kw)
                    lo = (spec.max_power_kw if spec.control_type == ControlType.ON_OFF_SWITCH
                          else minimum_active_power(spec.min_power_kw, spec.max_power_kw))
                    if is_leq(hi, 0, EPS_KW) or not is_leq(lo, hi, EPS_KW):
                        continue
                    hi = max(lo, hi)
                    used = lo if equal else hi
                    if equal:
                        pending[sid].append((r, port, lo, hi))
                    else:
                        record(r, port, t, hi)
                    grid -= used
                    station_left[sid] = local - used
                    taken.add(port)
                    break
                else:
                    continue
                if group in free:
                    free[group].pop(port, None)
            if equal:
                rows = []
                bounds = []
                for sid, entries in pending.items():
                    check()
                    local_bounds = [(lo, hi) for _, _, lo, hi in entries]
                    limits = _fill(local_bounds, p.stations[sid].station_power_kw)
                    rows.extend(entries)
                    bounds.extend((entry[2], limit) for entry, limit in zip(entries, limits))
                for (r, port, _, _), kw in zip(rows, _fill(bounds, p.grid_cap(t))):
                    check()
                    if not is_leq(kw, 0, EPS_KW):
                        record(r, port, t, kw)
        check()
    except TimeoutError:
        sol.status = SolverStatus.FALLBACK
    sol.shortfall = {rid: snap(remaining.get(rid, r.remaining_kwh)) for rid, r in p.requests.items()}
    return sol


# Số lượt quét dời khối tối đa; dừng sớm khi một lượt không dời được xe nào.
PRICE_SWEEPS = 3
# Bước dời khối dừng khi LLF đã dùng tỷ lệ này của ngân sách, chừa thời gian dựng JSON.
PRICE_SHIFT_BUDGET_SHARE = 0.8
# Chênh chi phí nhỏ hơn mức này (VND) coi như bằng nhau để không dời khối vô ích.
COST_EPS_VND = 1e-6


def _runs(slots: Slots, begin: int) -> list[tuple[int, int]]:
    """Tách cửa sổ sạc thành các đoạn slot liền nhau [a, b) bắt đầu từ begin."""
    if isinstance(slots, range):
        start = max(begin, slots.start)
        return [(start, slots.stop)] if start < slots.stop else []
    runs: list[tuple[int, int]] = []
    for t in slots:
        if t < begin:
            continue
        if runs and runs[-1][1] == t:
            runs[-1] = (runs[-1][0], t + 1)
        else:
            runs.append((t, t + 1))
    return runs


def llf_order(p: NormProblem, r: NormRequest) -> tuple:
    """Thứ tự chung của LLF: xe có cam kết → priority giảm dần → slack → deadline → giờ đến → request_id."""
    hours = (r.departure_time - p.t0_time).total_seconds() / 3600
    slack = hours - r.remaining_kwh / r.feasible_max_kw if r.feasible_max_kw > 0 else inf
    return (not r.commit_kwh, -r.priority_weight, slack, r.departure_time, r.arrival_time, r.request_id)


def _shift_to_cheaper(p: NormProblem, sol: Solution, end: float) -> int:
    """Dời khối sạc liền của từng xe sang giờ bắt đầu rẻ hơn trong phần công suất còn trống.

    Lịch LLF theo thời gian là điểm xuất phát nên không xe nào thiếu điện hơn:
    mỗi xe chỉ đổi khối khi khối mới nạp nhiều điện hơn, hoặc nạp bằng mà rẻ hơn,
    và chỉ dùng công suất trạm/cụm/cổng còn trống sau khi trừ mọi xe khác.
    Xe đang sạc và xe bị khóa cổng xung đột giữ nguyên. Trả số lần dời khối.
    """
    dt, first, price = p.dt, p.first_mutable_slot, p.price
    started = dict(p.prior_on_slot)
    for (rid, _, t), kw in p.previous_schedule.items():
        if t < first and not is_leq(kw, 0, EPS_KW):
            started[rid] = t
    breaks = [t for t in range(max(1, first), p.T) if price[t] != price[t - 1]]
    grid_left = [p.grid_cap(t) for t in range(p.T)]
    station_left = {sid: [s.station_power_kw] * p.T for sid, s in p.stations.items()}
    blocks: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for (rid, pid, t), kw in sol.power.items():
        grid_left[t] -= kw
        station_left[p.ports[pid].station_id][t] -= kw
        blocks[rid].append((t, kw))

    available: list[tuple[NormRequest, int]] = []
    counts: Counter[str] = Counter()
    occupied: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    for r in p.requests.values():
        if not r.active_slots or not r.candidate_ports or r.port_lost:
            continue
        begin = max(first, r.active_slots.start)
        if begin >= r.active_slots.stop:
            continue
        available.append((r, begin))
        for port in r.candidate_ports:
            counts[port] += 1
        rid = r.request_id
        if r.locked_port_id:
            # Khóa giữ cổng cho xe từ đầu cửa sổ đến giờ rời, kể cả khi chưa cấp điện.
            occupied[r.locked_port_id].append((begin, r.departure_slot, rid))
        elif rid in blocks:
            occupied[sol.assign[rid]].append((min(blocks[rid])[0], r.departure_slot, rid))
    for intervals in occupied.values():
        intervals.sort()
    ranked: dict[int, tuple[str, ...]] = {}
    floors: dict[int, float] = {}

    def floor_of(port: str) -> float:
        spec = p.ports[port]
        return (spec.max_power_kw if spec.control_type == ControlType.ON_OFF_SWITCH
                else minimum_active_power(spec.min_power_kw, spec.max_power_kw))

    movers: list[tuple[NormRequest, int]] = []
    for r, begin in available:
        rid = r.request_id
        if rid in started or (r.locked_port_id and sol.assign.get(rid) != r.locked_port_id):
            continue  # Đang sạc, đã dừng, hoặc khóa cổng xung đột: không dời.
        group = id(r.candidate_ports)
        if group not in ranked:
            ranked[group] = tuple(sorted(r.candidate_ports, key=lambda port: (counts[port], port)))
            floors[group] = min(floor_of(port) for port in r.candidate_ports)
        movers.append((r, begin))
    movers.sort(key=lambda item: llf_order(p, item[0]))

    def port_free(port: str, a: int, b: int, rid: str) -> bool:
        for start, stop, owner in occupied[port]:
            if start >= b:
                return True
            if stop > a and owner != rid:
                return False
        return True

    def simulate(r: NormRequest, port: str, s: int) -> tuple[float, float, list[tuple[int, float]]]:
        """Cấp tối đa từng slot từ s đến khi đủ điện, hết cửa sổ, hoặc thiếu công suất."""
        spec = p.ports[port]
        on_off = spec.control_type == ControlType.ON_OFF_SWITCH
        lo = floor_of(port)
        local = station_left[r.station_id]
        left, cost, profile = r.remaining_kwh, 0.0, []
        t = s
        stop = min(r.departure_slot, p.T)
        while t < stop and t in r.active_slots and not is_leq(left, 0):
            cap = min(local[t], grid_left[t], left / dt, r.vehicle_max_kw, spec.max_power_kw)
            if is_leq(cap, 0, EPS_KW) or not is_leq(lo, cap, EPS_KW):
                break
            kw = spec.max_power_kw if on_off else max(lo, cap)
            profile.append((t, kw))
            cost += kw * dt * price[t]
            left = max(0.0, left - kw * dt)
            t += 1
        return left, cost, profile

    def apply(r: NormRequest, port: str, profile: list[tuple[int, float]], sign: float) -> None:
        local = station_left[r.station_id]
        for t, kw in profile:
            grid_left[t] -= sign * kw
            local[t] -= sign * kw
        if not r.locked_port_id and profile:
            interval = (profile[0][0], r.departure_slot, r.request_id)
            if sign > 0:
                insort(occupied[port], interval)
            else:
                occupied[port].remove(interval)

    moves = 0
    for _ in range(PRICE_SWEEPS):
        moved = 0
        for r, begin in movers:
            if perf_counter() >= end:
                return moves
            rid = r.request_id
            old = sorted(blocks.get(rid, ()))
            old_port = sol.assign.get(rid) if old else None
            if old:
                apply(r, old_port, old, -1)
            best_left = r.remaining_kwh - fsum(kw * dt for _, kw in old)
            best_cost = fsum(kw * dt * price[t] for t, kw in old)
            best: tuple[str, list[tuple[int, float]]] | None = None
            group = id(r.candidate_ports)
            options = (r.locked_port_id,) if r.locked_port_id else ranked[group]
            need = max(1, ceil(r.remaining_kwh / (r.feasible_max_kw * dt) - 1e-9))
            local = station_left[r.station_id]
            for a, b in _runs(r.active_slots, begin):
                b = min(b, p.T)
                if a >= b:
                    continue
                # Ứng viên: đầu đoạn, giờ bắt đầu muộn nhất, mốc đổi giá và mốc đổi giá trừ độ dài khối.
                picks = {a, max(a, b - need)}
                for c in breaks[bisect_left(breaks, a + 1):bisect_left(breaks, b + need)]:
                    picks.update(x for x in (c, c - need) if a <= x < b)
                if old and a <= old[0][0] < b:
                    picks.add(old[0][0])
                if r.hourly_rounding:
                    # Làm tròn theo giờ: chỉ bắt đầu lúc :00, xét mọi đầu giờ trong đoạn.
                    picks = {s for s in range(a, b) if hour_slot(p, s)}
                ordered = sorted(picks)
                # Ứng viên hết công suất: thêm slot đầu tiên phía sau còn đủ công suất sàn.
                for i, s in enumerate(ordered):
                    stop = ordered[i + 1] if i + 1 < len(ordered) else b
                    t = s
                    while t < stop and min(local[t], grid_left[t]) + EPS_KW < floors[group]:
                        t += 1
                    if s < t < stop and not r.hourly_rounding:
                        picks.add(t)
                for s in sorted(picks):
                    if min(local[s], grid_left[s]) + EPS_KW < floors[group]:
                        continue  # Slot đầu không đủ công suất sàn cho cổng nào trong nhóm.
                    for port in options:
                        if not r.locked_port_id and not port_free(port, s, r.departure_slot, rid):
                            continue
                        left, cost, profile = simulate(r, port, s)
                        if not profile:
                            continue
                        if (left < best_left - EPS_KWH
                                or (is_leq(left, best_left) and cost < best_cost - COST_EPS_VND)):
                            best_left, best_cost, best = left, cost, (port, profile)
                        break
            if best is None:
                if old:
                    apply(r, old_port, old, 1)
                continue
            port, profile = best
            for t, _ in old:
                del sol.power[rid, old_port, t]
            for t, kw in profile:
                sol.power[rid, port, t] = kw
            sol.assign[rid] = port
            sol.shortfall[rid] = snap(best_left)
            blocks[rid] = profile
            apply(r, port, profile, 1)
            moved += 1
        moves += moved
        if not moved:
            break
    return moves


def round_blocks(p: NormProblem, sol: Solution) -> int:
    """Kéo dài khối của xe chọn "Làm tròn theo giờ" để xe giữ cổng tối đa 1 slot sau khi sạc xong.

    Khối dài L slot được làm tròn lên bội số 1 giờ; nếu phần dư > HOURLY_HOLD_SLOTS thì thêm
    slot ngay sau khối với công suất sàn, lấy đúng lượng điện đó từ các slot công suất cao nhất
    (tổng kWh không đổi, không vượt trần trạm/cụm, cổng còn trống). Chỉ cổng liên tục làm được;
    không làm được thì giữ nguyên và Validator ghi xe vào rounding_misses. Trả số xe đã kéo dài.
    """
    dt = p.dt
    grid = [0.0] * p.T
    station: dict[tuple[str, int], float] = defaultdict(float)
    owner: dict[tuple[str, int], str] = {}
    runs: dict[str, list[int]] = defaultdict(list)
    for (rid, pid, t), kw in sol.power.items():
        grid[t] += kw
        station[p.ports[pid].station_id, t] += kw
        owner[pid, t] = rid
        runs[rid].append(t)
    done = 0
    for rid, slots in sorted(runs.items()):
        r = p.requests.get(rid)
        if r is None or not r.hourly_rounding or rid in p.prior_on_slot:
            continue
        slots.sort()
        start, length = slots[0], len(slots)
        pid = sol.assign[rid]
        port = p.ports[pid]
        if (start < p.first_mutable_slot or port.control_type == ControlType.ON_OFF_SWITCH
                or not hour_slot(p, start)):
            continue
        floor = minimum_active_power(port.min_power_kw, port.max_power_kw)
        extra = -length % HOURLY_BLOCK_SLOTS
        if extra <= HOURLY_HOLD_SLOTS:
            continue
        for add in (extra - HOURLY_HOLD_SLOTS, extra):
            new = list(range(start + length, start + length + add))
            hold = start + length + add if add < extra else None
            if not all(t < p.T and t < r.departure_slot and t in r.active_slots and (pid, t) not in owner
                       and is_leq(grid[t] + floor, p.grid_cap(t), EPS_KW)
                       and is_leq(station[r.station_id, t] + floor, p.stations[r.station_id].station_power_kw, EPS_KW)
                       for t in new):
                continue
            if hold is not None and hold < p.T and (hold >= r.departure_slot or (pid, hold) in owner):
                continue
            need = add * floor
            spare = sum(sol.power[rid, pid, t] - floor for t in slots)
            if spare + EPS_KW < need:
                continue
            for t in sorted(slots, key=lambda x: -sol.power[rid, pid, x]):
                take = min(need, sol.power[rid, pid, t] - floor)
                if take > 0:
                    sol.power[rid, pid, t] -= take
                    grid[t] -= take
                    station[r.station_id, t] -= take
                    need -= take
                if need <= 0:
                    break
            for t in new:
                sol.power[rid, pid, t] = floor
                grid[t] += floor
                station[r.station_id, t] += floor
                owner[pid, t] = rid
            done += 1
            break
    return done


def _commit_rank(p: NormProblem, sol: Solution) -> tuple[float, float]:
    """(kWh thiếu so với cam kết, thiếu điện có trọng số) để so hai lịch LLF."""
    energy: dict[str, float] = defaultdict(float)
    for (rid, _, _), kw in sol.power.items():
        energy[rid] += kw * p.dt
    gap = fsum(max(0.0, r.commit_kwh - energy[rid]) for rid, r in p.requests.items() if r.commit_kwh)
    return gap, fsum(r.priority_weight * sol.shortfall.get(rid, r.remaining_kwh) for rid, r in p.requests.items())


# Số lượt LLF chạy lại để giữ chỗ cổng cho xe bị phá cam kết.
COMMIT_REPAIR_ROUNDS = 2


def _allocate_llf(p: NormProblem) -> Solution:
    """LLF theo thời gian rồi dời từng khối sạc liền sang giờ rẻ hơn khi vẫn kịp giờ rời.

    Có cam kết kWh mà lượt thường phá cam kết của xe nào thì chạy lại, giữ chỗ cổng chỉ cho
    những xe đó (giữ chỗ mọi xe có cam kết làm LLF thiếu điện nhiều hơn hẳn), rồi giữ lịch tốt
    hơn theo (thiếu so với cam kết, thiếu điện có trọng số).
    """
    start = perf_counter()
    end = start + PRICE_SHIFT_BUDGET_SHARE * p.time_budget_ms / 1000
    rounding = any(r.hourly_rounding for r in p.requests.values())

    timings: dict[str, float] = {}

    def run(reserve: frozenset[str]) -> Solution:
        mark = perf_counter()
        sol = _allocate(p, Algorithm.LLF, reserve)
        shifted = perf_counter()
        if sol.status == SolverStatus.FEASIBLE:
            _shift_to_cheaper(p, sol, end)
        if rounding:
            round_blocks(p, sol)
        timings.setdefault("llf_greedy", (shifted - mark) * 1000)
        timings.setdefault("llf_price_shift", (perf_counter() - shifted) * 1000)
        return sol

    sol = run(frozenset())
    mark = perf_counter()
    reserve: frozenset[str] = frozenset()
    best = _commit_rank(p, sol)
    for _ in range(COMMIT_REPAIR_ROUNDS):
        if best[0] <= 1e-3 or perf_counter() >= start + 0.5 * (end - start):
            break
        energy: dict[str, float] = defaultdict(float)
        for (rid, _, _), kw in sol.power.items():
            energy[rid] += kw * p.dt
        broken = {rid for rid, r in p.requests.items() if r.commit_kwh and energy[rid] + 1e-3 < r.commit_kwh}
        if broken <= reserve:
            break
        reserve |= broken
        candidate = run(reserve)
        rank = _commit_rank(p, candidate)
        if rank[0] < best[0] - 1e-3 or (rank[0] <= best[0] + 1e-3 and rank[1] < best[1] - EPS_KWH):
            sol, best = candidate, rank
    if reserve:
        timings["llf_commit_repair"] = (perf_counter() - mark) * 1000
    sol.stage_ms = timings
    return sol


def _solve(problem: NormProblem, algorithm: Algorithm) -> Solution:
    """Giữ slot đóng băng và chỉ phân bổ phần nhu cầu còn lại."""
    frozen = {k:v for k,v in problem.previous_schedule.items()
              if k[2] < problem.first_mutable_slot and not is_leq(v, 0, EPS_KW)}
    allocate = _allocate_llf if algorithm == Algorithm.LLF else lambda q: _allocate(q, algorithm)
    if not frozen:
        return allocate(problem)
    reqs = problem.requests.copy()
    for (rid,pid,_), kw in frozen.items():
        r = reqs[rid]
        if pid not in r.candidate_ports or (r.locked_port_id and r.locked_port_id != pid):
            raise ValueError("Dòng freeze không tương thích cổng của xe")
        reqs[rid] = replace(r, locked_port_id=pid, candidate_ports=(pid,),
                            remaining_kwh=max(0, r.remaining_kwh-kw*problem.dt),
                            commit_kwh=max(0.0, r.commit_kwh-kw*problem.dt), hourly_rounding=False)
    sol = allocate(replace(problem,requests=reqs))
    for (rid,pid,t), kw in frozen.items():
        sol.assign[rid] = pid
        sol.power[rid,pid,t] = kw
    return sol


def solve_llf(problem: NormProblem) -> Solution:
    """Tiếp tục cấp điện cho các xe đang sạc rồi ưu tiên xe ít thời gian dự phòng."""
    return _solve(problem, Algorithm.LLF)


def solve_fcfs(problem: NormProblem) -> Solution:
    """Ưu tiên xe đến sớm, phá hòa bằng mã yêu cầu."""
    return _solve(problem, Algorithm.FCFS)


def solve_edf(problem: NormProblem) -> Solution:
    """Ưu tiên xe rời đi sớm, phá hòa bằng mã yêu cầu."""
    return _solve(problem, Algorithm.EDF)


def solve_equal_share(problem: NormProblem) -> Solution:
    """Nhận mức sàn theo mã xe rồi chia đều phần công suất khả dụng."""
    return _solve(problem, Algorithm.EQUAL_SHARE)


def solve_asap(problem: NormProblem) -> Solution:
    """Cấp tối đa ngay khi có cổng, bỏ trần trạm và cụm để đối chứng."""
    return _solve(problem, Algorithm.ASAP)


SOLVERS: dict[str, Callable[[NormProblem], Solution]] = {
    "LLF": solve_llf, "FCFS": solve_fcfs, "EDF": solve_edf,
    "EQUAL_SHARE": solve_equal_share, "ASAP": solve_asap,
}


def compute_kpi(problem: NormProblem, solution: Solution) -> KPI:
    """Đánh giá xe cần giải; mỗi lần vượt trần trạm hoặc cụm trong một slot tính một lỗi."""
    allocated: dict[str, float] = defaultdict(float)
    stations: dict[tuple[str, int], float] = defaultdict(float)
    grid: dict[int, float] = defaultdict(float)
    cost = 0.0
    for (rid, port, t), kw in solution.power.items():
        kw = snap(kw, EPS_KW)
        energy = kw * problem.dt
        allocated[rid] += energy
        cost += energy * problem.price[t]
        stations[problem.ports[port].station_id, t] += kw
        grid[t] += kw
    fractions = []
    missing = []
    for rid, r in problem.requests.items():
        fractions.append(min(1.0, allocated[rid] / r.remaining_kwh))
        missing.append(snap(solution.shortfall.get(rid, max(0.0, r.remaining_kwh - allocated[rid]))))
    n = len(fractions)
    squares = fsum(x*x for x in fractions)
    fairness = min(1.0, fsum(fractions)**2 / (n*squares)) if squares else float(not n)
    violations = sum(not is_leq(v, problem.grid_cap(t), EPS_KW) for t, v in grid.items())
    violations += sum(not is_leq(v, problem.stations[s].station_power_kw, EPS_KW) for (s, _), v in stations.items())
    return KPI(total_shortfall_kwh=fsum(missing), total_cost_vnd=cost,
               peak_power_kw=max(grid.values(), default=0.0), fairness=fairness,
               on_time_rate=sum(is_leq(x, 0) for x in missing) / n if n else 1.0,
               cap_violations=violations)
