"""Bộ giải MPC dùng SCIP cho công suất thực và GLOP cho trường hợp tuyến tính."""

from __future__ import annotations

import logging
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from dataclasses import replace
from threading import Timer
from time import perf_counter

from . import settings
from .baselines import solve_llf
from .normalizer import NormProblem, Solution, hour_slot
from .schemas import Algorithm, FallbackReason, SolverStatus
from .settings import (COMMIT_EPS_KWH, DECOMPOSE_THRESHOLD, EPS_KW, EPS_KWH, HOURLY_BLOCK_SLOTS,
                       is_leq, is_zero, minimum_active_power, snap)
from .validator import validate_solution


BENCHMARK_SEED: ContextVar[int] = ContextVar("benchmark_seed", default=42)
LOG = logging.getLogger(__name__)


def _stop(best: Solution, reason: FallbackReason) -> Solution:
    if best.status == SolverStatus.FALLBACK:
        return replace(best, fallback_reason=reason)
    return best


def _solve_stage(model, stage_ms: int, lp: bool) -> int:
    """Giải một tầng trong stage_ms; hết giờ mà chưa có nghiệm luôn trả NOT_SOLVED."""
    model.SetTimeLimit(stage_ms)
    if lp or sys.platform != "win32":
        return model.Solve()
    # SCIP's CPU clock advances differently from elapsed time on Windows.
    fired = []

    def interrupt() -> None:
        fired.append(True)
        model.InterruptSolve()

    timeout = Timer(stage_ms / 1000, interrupt)
    timeout.start()
    try:
        status = model.Solve()
    finally:
        timeout.cancel()
        timeout.join()
    # Trên Windows, ngắt bằng đồng hồ khi SCIP chưa có nghiệm (thường vẫn đang presolve)
    # được OR-Tools báo ABNORMAL; về bản chất đây là hết ngân sách thời gian.
    if fired and status == model.ABNORMAL:
        return model.NOT_SOLVED
    return status


# SCIP chấp nhận vi phạm ràng buộc cỡ 1e-6 tương đối (~1e-4 kW ở trần 100 kW) trong khi
# Validator chỉ cho 1e-6 tuyệt đối. Vi phạm nhỏ hơn ngưỡng này được sửa bằng cách GIẢM công suất.
POLISH_KW = 1e-3


def polish(p: NormProblem, sol: Solution, fixed: dict[tuple[str, str, int], float]) -> None:
    """Sửa sai số dung sai của solver để nghiệm thỏa đúng trần; không bao giờ nới trần.

    Slot vượt trần trạm/cụm trong phạm vi POLISH_KW: giảm công suất của xe cổng liên tục có
    công suất lớn nhất (không chạm slot đóng băng, không xuống dưới sàn). Sau đó điện thiếu
    được tính lại từ chính các dòng công suất để khớp cân bằng năng lượng của Validator.
    """
    margin = EPS_KW / 10
    rows: dict[int, list[tuple[str, str, int]]] = defaultdict(list)
    for key in sol.power:
        rows[key[2]].append(key)
    for t, keys in rows.items():
        groups = [(p.grid_cap(t), keys)]
        by_station: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
        for key in keys:
            by_station[p.ports[key[1]].station_id].append(key)
        groups += [(p.stations[sid].station_power_kw, ks) for sid, ks in by_station.items()]
        for cap, ks in groups:
            excess = sum(sol.power[k] for k in ks) - cap
            if excess <= 0 or excess > POLISH_KW:
                continue
            for k in sorted(ks, key=lambda key: -sol.power[key]):
                port = p.ports[k[1]]
                if k in fixed or port.control_type == "ON_OFF_SWITCH":
                    continue
                floor = minimum_active_power(port.min_power_kw, port.max_power_kw)
                take = min(excess + margin, sol.power[k] - floor)
                if take > 0:
                    sol.power[k] -= take
                    excess -= take
                if excess <= 0:
                    break
    energy: dict[str, float] = defaultdict(float)
    for (rid, _, _), kw in sol.power.items():
        energy[rid] += kw * p.dt
    for k in sorted(sol.power, key=lambda key: -key[2]):
        rid, pid, _ = k
        over = energy[rid] - p.requests[rid].remaining_kwh
        port = p.ports[pid]
        if over <= 0 or over > POLISH_KW * p.dt * p.T or k in fixed or port.control_type == "ON_OFF_SWITCH":
            continue
        # Cấp dư nhu cầu do dung sai: bớt ở slot muộn nhất còn trên sàn.
        take = min(over / p.dt + margin, sol.power[k] - minimum_active_power(port.min_power_kw, port.max_power_kw))
        if take > 0:
            sol.power[k] -= take
            energy[rid] -= take * p.dt
    for rid, r in p.requests.items():
        left = r.remaining_kwh - energy.get(rid, 0.0)
        if is_leq(-left, POLISH_KW * p.dt):
            sol.shortfall[rid] = snap(max(0.0, left))


def _energy(p: NormProblem, sol: Solution) -> dict[str, float]:
    energy: dict[str, float] = defaultdict(float)
    for (rid, _, _), kw in sol.power.items():
        energy[rid] += kw * p.dt
    return energy


def commit_gap(p: NormProblem, sol: Solution, soft_only: bool = False) -> float:
    """Tổng số kWh còn thiếu so với cam kết (EV-N06); soft_only chỉ tính cam kết hạ thành phạt."""
    energy = _energy(p, sol)
    return sum(max(0.0, r.commit_kwh - energy[rid]) for rid, r in p.requests.items()
               if r.commit_kwh and (r.commit_soft or not soft_only))


def hard_commits_kept(p: NormProblem, sol: Solution) -> bool:
    """Nghiệm giữ đủ mọi cam kết cứng (không do cổng/trạm hỏng), dung sai COMMIT_EPS_KWH."""
    energy = _energy(p, sol)
    return all(energy[rid] + COMMIT_EPS_KWH >= r.commit_kwh for rid, r in p.requests.items()
               if r.commit_kwh and not r.commit_soft)


def commit_weight(p: NormProblem) -> float:
    """Hệ số phạt cam kết hạ cấp so với 1 kWh thiếu điện có trọng số: lớn hơn mọi priority."""
    return 10 * (1 + max((r.priority_weight for r in p.requests.values()), default=1.0))


def time_groups(p: NormProblem) -> tuple[int, int]:
    """Trả (số slot mỗi khối gộp, slot bắt đầu gộp) theo cấu hình MPC."""
    k = settings.MPC_BLOCK_MINUTES // 15
    return k, p.first_mutable_slot + round(settings.MPC_FINE_HOURS * 4)


def _optimize(p: NormProblem, prefer_lp: bool, seed: Solution | None = None,
              label: Algorithm | None = None, single: bool = False) -> Solution:
    """Chạy mô hình và gắn thời gian từng giai đoạn (stage_ms) vào nghiệm trả về.

    seed: nghiệm LLF đã có (hợp lệ với p) để khỏi giải lại; label: tên thuật toán ghi vào nghiệm.
    """
    timings: dict[str, float] = {}
    sol = _optimize_timed(p, prefer_lp, timings, seed, label, single)
    sol.stage_ms = {**sol.stage_ms, **timings}
    return sol


def _optimize_timed(p: NormProblem, prefer_lp: bool, timings: dict[str, float],
                    given_seed: Solution | None = None, label: Algorithm | None = None,
                    single: bool = False) -> Solution:
    """Tối ưu lần lượt thiếu điện, công bằng theo nhóm, giá và độ ổn định.

    single=True (bài toán con của Master LP): một tầng duy nhất M·thiếu điện có trọng số + chi phí
    với M = 1000 × giá cao nhất + 1, để SCIP dùng trọn thời gian thay vì presolve lại mỗi tầng.
    """
    from ortools.linear_solver import pywraplp

    begin = perf_counter()
    # Chừa 10% ngân sách: SCIP trên Windows có thể dừng trễ vài trăm ms sau khi bị ngắt.
    end = begin+0.9*p.time_budget_ms/1000
    old = p.previous_schedule
    fixed = {k:v for k,v in old.items() if k[2]<p.first_mutable_slot and not is_zero(v, EPS_KW)}
    seed = given_seed or solve_llf(replace(p,time_budget_ms=p.time_budget_ms//5))
    seed = replace(seed, stage_ms={})
    timings["llf_seed"] = (perf_counter()-begin)*1000
    seed.status = SolverStatus.FALLBACK
    if not validate_solution(p,seed).ok:
        raise ValueError("Lịch khóa không khả thi")
    occupied = set()
    lp = prefer_lp
    if lp:
        for r in p.requests.values():
            if r.candidate_ports and (len(r.candidate_ports)>1 or len(r.active_slots)>2
                                      or r.request_id in p.prior_on_slot or r.hourly_rounding):
                lp=False
                break
            for pid in r.candidate_ports:
                port = p.ports[pid]
                times = {(pid,t) for t in r.active_slots}
                if not is_zero(port.min_power_kw, EPS_KW) or port.control_type!="CONTINUOUS" or occupied & times:
                    lp=False
                    break
                occupied.update(times)
    block, coarse_from = time_groups(p)
    aggregated = block > 1 and coarse_from < p.T

    def group(t: int) -> int:
        """Slot đại diện: giữ nguyên slot 15 phút ở phần đầu, gộp khối phía sau."""
        return t if not aggregated or t < coarse_from else coarse_from + (t - coarse_from) // block * block

    m = pywraplp.Solver.CreateSolver("GLOP" if lp else "SCIP")
    if m is None:
        raise RuntimeError("Thiếu backend OR-Tools")
    if not lp:
        m.SetNumThreads(1)
        parameters = f"randomization/randomseedshift = {BENCHMARK_SEED.get() % 2147483647}"
        if sys.platform == "win32":
            # SCIP's Windows wall clock can report a whole second during presolve.
            parameters += "\ntiming/clocktype = 1"
        m.SetSolverSpecificParametersAsString(parameters)
    ps, xs, gaps, floors = {}, {}, {}, {}
    # Cam kết kWh: cứng thì chặn biến thiếu điện; hạ cấp (cổng/trạm hỏng) thì phạt rất nặng.
    commit_gaps: dict[str, object] = {}
    has_hard_commit = False
    # Slot xe làm tròn theo giờ còn giữ cổng sau khi sạc xong: chặn xe khác dùng cổng đó.
    holds: dict[tuple[str, int], list] = defaultdict(list)
    # Biến dùng chung cho mọi slot 15 phút trong cùng khối gộp: (rid, pid, slot đại diện).
    shared: dict[tuple[str, str, int], tuple] = {}
    ports, stations, grid = defaultdict(list),defaultdict(list),defaultdict(list)
    peak = m.NumVar(0,p.grid_limit_kw,"")
    costs, penalties, hints = [], [], []
    for rid,r in p.requests.items():
        energy, picks = [], []
        on_by_slot = defaultdict(list)
        seed_slots = set()
        gap = gaps[rid] = m.NumVar(0,r.remaining_kwh,"")
        if r.commit_kwh:
            if r.commit_soft:
                cg = commit_gaps[rid] = m.NumVar(0, r.commit_kwh, "")
                m.Add(cg >= gap - (r.remaining_kwh - r.commit_kwh))
            else:
                gap.SetUb(max(0.0, r.remaining_kwh - r.commit_kwh))
                has_hard_commit = True
        if r.priority_weight not in floors:
            floors[r.priority_weight] = m.NumVar(0,1,"")
        m.Add(r.remaining_kwh*floors[r.priority_weight]<=r.remaining_kwh-gap)
        for pid in r.candidate_ports:
            port = p.ports[pid]
            if not lp:
                y = m.BoolVar("")
                picks.append(y)
                if r.locked_port_id==pid:
                    m.Add(y==1)
                hints.append((y,int(seed.assign.get(rid)==pid)))
            for t in r.active_slots:
                if perf_counter()>=end:
                    return _stop(seed, FallbackReason.TIME_BUDGET_EXHAUSTED)
                k=rid,pid,t
                if t<p.first_mutable_slot and k not in fixed:
                    continue
                hi=min(r.vehicle_max_kw,port.max_power_kw)
                if is_leq(hi, 0, EPS_KW):
                    continue
                g = group(t)
                if (rid, pid, g) in shared:
                    # Slot thuộc khối gộp đã có biến: cùng công suất và trạng thái bật cả khối.
                    v, x = shared[rid, pid, g]
                    ps[k] = v
                    if not lp:
                        xs[k] = x
                        ports[pid,t].append(x)
                        on_by_slot[t].append(x)
                        if k in seed.power:
                            seed_slots.add(t)
                else:
                    v=ps[k]=m.NumVar(0,hi,"")
                    x = None
                    # m.Add overloads these operators to create exact symbolic MILP constraints.
                    # EPS_KW is for checks on concrete floating-point solver results, never to relax caps.
                    if k in fixed:
                        m.Add(v==fixed[k])
                    if not lp:
                        x=xs[k]=m.BoolVar("")
                        m.Add(x<=y)
                        ports[pid,t].append(x)
                        on_by_slot[t].append(x)
                        m.Add(v<=hi*x)
                        if port.control_type=="ON_OFF_SWITCH":
                            m.Add(v==port.max_power_kw*x)
                        else:
                            # Nếu sàn đầu vào là 0, biến bật vẫn phải có công suất
                            # dương vượt dung sai của validator.
                            minimum = minimum_active_power(port.min_power_kw, min(hi, fixed.get(k, hi)))
                            m.Add(v>=minimum*x)
                        hints.extend([(x,int(k in seed.power)),(v,seed.power.get(k,0))])
                        if k in seed.power:
                            seed_slots.add(t)
                    shared[rid, pid, g] = (v, x)
                grid[t].append(v)
                stations[r.station_id,t].append(v)
                energy.append(v*p.dt)
                costs.append(v*(p.dt*p.price[t]))
                if old and t>=p.first_mutable_slot:
                    d=m.NumVar(0,m.infinity(),"")
                    m.Add(d>=v-old.get(k,0))
                    m.Add(d>=old.get(k,0)-v)
                    penalties.append(d)
        if picks:
            m.Add(m.Sum(picks)<=1)
        if on_by_slot:
            previous_on = p.prior_on_slot.get(rid)
            rounding = (r.hourly_rounding and previous_on is None
                        and not any(k[0] == rid for k in fixed))
            starts = []
            for t, indicators in on_by_slot.items():
                if aggregated and t - 1 in on_by_slot and group(t - 1) == group(t):
                    continue  # Cùng khối gộp với slot trước nên không thể bắt đầu ở đây.
                start = m.BoolVar("")
                before = 1 if t - 1 == previous_on else m.Sum(on_by_slot.get(t - 1, ()))
                on = m.Sum(indicators)
                m.Add(start >= on - before)
                m.Add(start <= on)
                m.Add(start <= 1 - before)
                if rounding and not hour_slot(p, t):
                    m.Add(start == 0)  # Làm tròn theo giờ: khối chỉ bắt đầu lúc :00.
                starts.append(start)
                hints.append((start, int(t in seed_slots and t - 1 not in seed_slots
                                         and t - 1 != previous_on)))
            m.Add(m.Sum(starts) <= int(previous_on is None))
            if rounding:
                # Số slot sạc L = 4q - e: khối làm tròn lên bội số 1 giờ, e = 1 nghĩa là xe giữ
                # cổng thêm 1 slot (15 phút) sau khi sạc xong; slot giữ đó phải còn trong giờ đỗ
                # và không có xe khác cấp điện tại cổng.
                blocks = m.IntVar(0, p.T // HOURLY_BLOCK_SLOTS + 1, "")
                idle = m.BoolVar("")
                m.Add(m.Sum([x for xs_t in on_by_slot.values() for x in xs_t])
                      == HOURLY_BLOCK_SLOTS * blocks - idle)
                for pid in r.candidate_ports:
                    for t in sorted(on_by_slot):
                        x_prev = xs.get((rid, pid, t))
                        if x_prev is None:
                            continue
                        nxt = t + 1
                        if nxt >= p.T:
                            continue
                        x_next = xs.get((rid, pid, nxt))
                        if x_next is None or nxt >= r.departure_slot:
                            m.Add(idle <= 1 - x_prev)  # Khối kết thúc sát giờ rời/đóng cửa: không giữ cổng.
                            continue
                        hold = m.NumVar(0, 1, "")
                        m.Add(hold >= x_prev - x_next + idle - 1)
                        holds[pid, nxt].append(hold)
        m.Add(m.Sum(energy)+gap==r.remaining_kwh)
    switches={}
    for (pid,t),vs in ports.items():
        total=m.Sum(vs)
        m.Add(total+m.Sum(holds.get((pid,t),[]))<=1)
        if p.ports[pid].control_type=="ON_OFF_SWITCH":
            switches[pid,t]=total
    for pid,t in sorted(switches.keys()|{(pid,t+1) for pid,t in switches if t+1<p.T}):
        delta=switches.get((pid,t),0)-switches.get((pid,t-1),0)
        d=m.NumVar(0,1,"")
        m.Add(d>=delta)
        m.Add(d>=-delta)
        penalties.append(d)
    for (sid,t),vs in stations.items():
        m.Add(m.Sum(vs)<=p.stations[sid].station_power_kw)
    seed_energy = _energy(p, seed)
    # LLF không giữ cứng được cam kết; khi seed phá cam kết cứng thì cam kết đứng trên mốc seed.
    seed_kept = hard_commits_kept(p, seed)
    for t, vs in grid.items():
        m.Add(m.Sum(vs)<=peak)
        if p.grid_limit_by_slot is not None:
            m.Add(m.Sum(vs)<=p.grid_cap(t))
    if hints:
        m.SetHint(*zip(*hints))
    objectives=[m.Sum([p.requests[r].priority_weight*g for r,g in gaps.items()]),
                *[-floors[w] for w in sorted(floors,reverse=True)],m.Sum(costs),peak+m.Sum(penalties)]
    names=["shortfall",*[f"fairness_w{w:g}" for w in sorted(floors,reverse=True)],"cost","peak_stability"]
    short_expr = objectives[0]
    commit_expr = m.Sum(list(commit_gaps.values())) if commit_gaps else None
    if commit_expr is not None:
        objectives = [commit_expr, *objectives]
        names = ["commitment", *names]
    if single:
        big = 1000*max(p.price, default=1)+1
        weighted_obj = short_expr*big+m.Sum(costs)
        if commit_expr is not None:
            weighted_obj += commit_expr*(big*commit_weight(p))
        objectives=[weighted_obj]
        names=["weighted"]
    timings["model_build"] = (perf_counter()-begin)*1000 - timings["llf_seed"]
    def weighted_shortfall(solution: Solution) -> float:
        return sum(p.requests[r].priority_weight * solution.shortfall[r] for r in gaps)

    seed_weighted = weighted_shortfall(seed)
    seed_total = sum(seed.shortfall[r] for r in gaps)
    seed_soft = sum(max(0.0, p.requests[r].commit_kwh - seed_energy[r]) for r in commit_gaps)
    if seed_kept:
        m.Add(short_expr <= seed_weighted + EPS_KWH)
        m.Add(m.Sum(list(gaps.values())) <= seed_total + EPS_KWH)
        if commit_expr is not None:
            m.Add(commit_expr <= seed_soft + EPS_KWH)
    # Bound cumulative rounding error for a whole slot and for a long session.
    rounding_error = EPS_KW / max(1, len(p.requests), p.T * p.dt)
    best=seed
    all_optimal = True
    last_reason = FallbackReason.TIME_BUDGET_EXHAUSTED
    for i,obj in enumerate(objectives):
        ms=int((end-perf_counter())*1000)
        if ms<=0:
            return _stop(best, FallbackReason.TIME_BUDGET_EXHAUSTED)
        m.Minimize(obj)
        stage_ms = max(1, ms // (len(objectives) - i))
        stage_start = perf_counter()
        status = _solve_stage(m, stage_ms, lp)
        timings[f"milp_{names[i]}"] = (perf_counter()-stage_start)*1000
        all_optimal &= status == m.OPTIMAL
        if status == m.NOT_SOLVED:
            LOG.info("Tầng %d hết thời gian trước khi có nghiệm", i)
            last_reason = FallbackReason.TIME_BUDGET_EXHAUSTED
            continue
        if status not in (m.OPTIMAL,m.FEASIBLE):
            LOG.info("Tầng %d: OR-Tools status=%s", i, status)
            if status == m.INFEASIBLE and has_hard_commit and not seed_kept:
                # Không lịch nào giữ đủ mọi số kWh đã cam kết: trả LLF (ưu tiên xe có cam kết).
                return _stop(best, FallbackReason.COMMITMENT_INFEASIBLE)
            if aggregated and status == m.INFEASIBLE:
                # Lưới gộp không biểu diễn được lịch tốt bằng nghiệm LLF ban đầu.
                return _stop(best, FallbackReason.SEED_NOT_IMPROVED)
            return _stop(best, FallbackReason.SOLVER_ERROR)
        sol=Solution({}, {},SolverStatus.FEASIBLE,label or (Algorithm.LP_MPC if lp else Algorithm.MILP_MPC),
                     {rid:snap(max(0,g.solution_value())) for rid,g in gaps.items()})
        for rid,r in p.requests.items():
            if r.locked_port_id in r.candidate_ports:
                sol.assign[rid]=r.locked_port_id
        for k,v in ps.items():
            rid, pid, _ = k
            port = p.ports[pid]
            kw = snap(v.solution_value(), EPS_KW)
            if port.control_type == "ON_OFF_SWITCH":
                kw = port.max_power_kw if xs[k].solution_value() > 0.5 else 0.0
            elif k in fixed:
                kw = fixed[k]
            else:
                rounded = round(kw, 6)
                if is_zero(kw - rounded, rounding_error):
                    kw = rounded
            if not is_zero(kw, EPS_KW):
                sol.assign[rid] = pid
                sol.power[k] = kw
        polish(p, sol, fixed)
        report = validate_solution(p, sol, strict=True)
        if not report.ok:
            LOG.info("Tầng %d: validator từ chối nghiệm: %s", i, report.violations[:3])
            return _stop(best, FallbackReason.SOLVER_ERROR)
        weighted = weighted_shortfall(sol)
        soft = commit_gap(p, sol, soft_only=True)
        # Sai số dung sai sau polish được coi là bằng nhau, không phải nghiệm tệ hơn.
        tol = max(EPS_KWH, POLISH_KW * p.dt * len(p.requests))
        refs = ([seed] if seed_kept else []) + ([best] if best is not seed else [])
        if (any(not is_leq(soft, commit_gap(p, ref, soft_only=True), tol)
                or (is_leq(commit_gap(p, ref, soft_only=True), soft, tol)
                    and not is_leq(weighted, weighted_shortfall(ref), tol)) for ref in refs)
                or (seed_kept and not is_leq(sum(sol.shortfall.values()), seed_total, tol))):
            LOG.info("Tầng %d: nghiệm vượt giới hạn điện thiếu", i)
            return _stop(best, FallbackReason.SOLVER_ERROR)
        if (status == m.FEASIBLE and i == 0 and seed_kept and is_leq(seed_soft, soft)
                and is_leq(seed_weighted, weighted) and not single):
            # Ràng buộc seed đã có trong mô hình. Dùng thời gian còn lại cho các tầng sau.
            last_reason = FallbackReason.SEED_NOT_IMPROVED
            continue
        best=sol
        if i==len(objectives)-1 and all_optimal:
            best.status=SolverStatus.OPTIMAL
        elif i<len(objectives)-1:
            # Slack for lexicographic objective locking (also applies to price and fairness).
            m.Add(obj<=m.Objective().Value()+1e-8)
    return _stop(best, last_reason)


def solve_milp(problem: NormProblem, time_budget_ms: int | None = None) -> Solution:
    """Giải MILP đầy đủ (SCIP chọn cả cổng); vượt ngưỡng thì tách theo trạm bằng Master LP."""
    p = problem if time_budget_ms is None else replace(problem,time_budget_ms=time_budget_ms)
    if len(p.requests) > DECOMPOSE_THRESHOLD:
        return solve_master_lp(p)
    return _optimize(p,False)


def solve_lp(problem: NormProblem, time_budget_ms: int | None = None) -> Solution:
    """LP_MPC: bước 1 gán cổng theo LLF, bước 2 giải công suất với cổng đã cố định.

    Dùng GLOP khi không cần biến nhị phân; vẫn là MILP (SCIP) khi có cổng ON_OFF hoặc
    cần giữ khối sạc liền. Vượt ngưỡng thì tách theo trạm bằng Master LP.
    """
    p = problem if time_budget_ms is None else replace(problem,time_budget_ms=time_budget_ms)
    if len(p.requests) > DECOMPOSE_THRESHOLD:
        return solve_master_lp(p)
    start = perf_counter()
    seed = solve_llf(replace(p, time_budget_ms=max(1, p.time_budget_ms // 5)))
    seed_ms = (perf_counter() - start) * 1000
    left = max(1, int(p.time_budget_ms - seed_ms))
    sol = _optimize(replace(fix_ports(p, seed), time_budget_ms=left), True, seed, Algorithm.LP_MPC)
    sol.stage_ms = {**sol.stage_ms, "llf_seed": seed_ms}
    return sol


def fix_ports(p: NormProblem, seed: Solution) -> NormProblem:
    """Bước gán cổng: mỗi xe giữ đúng cổng LLF đã chọn.

    Xe chưa được LLF cấp cổng nhận cổng ứng viên bận ít nhất trong cửa sổ của xe,
    phá hòa bằng số xe đã gán thêm vào cổng đó rồi mã cổng.
    """
    busy: dict[str, set[int]] = defaultdict(set)
    for _, pid, t in seed.power:
        busy[pid].add(t)
    extra: dict[str, int] = defaultdict(int)
    changed = {}
    for rid, r in sorted(p.requests.items()):
        if len(r.candidate_ports) <= 1:
            continue
        port = seed.assign.get(rid)
        if port not in r.candidate_ports:
            port = min(r.candidate_ports, key=lambda j: (sum(t in busy[j] for t in r.active_slots), extra[j], j))
            extra[port] += 1
        changed[rid] = replace(r, candidate_ports=(port,),
                               feasible_max_kw=min(r.vehicle_max_kw, p.ports[port].max_power_kw))
    return replace(p, requests=p.requests | changed) if changed else p


def _cost(p: NormProblem, sol: Solution) -> float:
    return sum(kw * p.dt * p.price[t] for (_, _, t), kw in sol.power.items())


def _weighted(p: NormProblem, sol: Solution) -> float:
    return sum(r.priority_weight * sol.shortfall.get(rid, r.remaining_kwh) for rid, r in p.requests.items())


def _better(p: NormProblem, a: Solution, b: Solution) -> bool:
    """a tốt hơn b theo thứ tự từ điển: thiếu so với cam kết, thiếu điện có trọng số, rồi chi phí điện."""
    ca, cb = commit_gap(p, a), commit_gap(p, b)
    if not is_leq(ca, cb, COMMIT_EPS_KWH):
        return False
    if ca < cb - COMMIT_EPS_KWH:
        return True
    wa, wb = _weighted(p, a), _weighted(p, b)
    if not is_leq(wa, wb, EPS_KWH):
        return False
    return wa < wb - EPS_KWH or _cost(p, a) < _cost(p, b) - 1e-6


def _frozen_station_load(p: NormProblem) -> dict[tuple[str, int], float]:
    load: dict[tuple[str, int], float] = defaultdict(float)
    for (rid, pid, t), kw in p.previous_schedule.items():
        if t < p.first_mutable_slot and rid in p.requests and not is_zero(kw, EPS_KW):
            load[p.ports[pid].station_id, t] += kw
    return load


def master_budgets(p: NormProblem, seed: Solution, deadline: float) -> tuple[dict[str, list[float]], bool]:
    """Master LP: chia trần cụm thành ngân sách công suất từng trạm theo slot.

    Ngân sách của trạm s tại slot t = tải của s trong nghiệm LLF + một phần trần cụm còn dư.
    Phần dư chia theo lượng công suất mà LP liên tục trên toàn cụm muốn cấp thêm cho trạm
    (LP bỏ ràng buộc khối liền và độc quyền cổng: min Σ M·w·thiếu + Σ giá·p·Δt, Σ trạm ≤ trần
    trạm, Σ cụm ≤ trần cụm). Nhờ neo vào tải LLF, mỗi trạm luôn tái tạo được phần lịch LLF
    của mình nên không trạm nào tệ hơn LLF. Luôn có Σ ngân sách ≤ trần cụm và ngân sách ≤
    trần trạm. GLOP hết giờ thì chia phần dư theo khoảng trống của trạm. Trả (ngân sách, dùng LP?).
    """
    from ortools.linear_solver import pywraplp

    first, dt = p.first_mutable_slot, p.dt
    frozen = _frozen_station_load(p)
    load: dict[tuple[str, int], float] = defaultdict(float)
    used_lp = False
    m = pywraplp.Solver.CreateSolver("GLOP")
    ms = int((deadline - perf_counter()) * 1000)
    if m is not None and ms > 50:
        big = 1000 * max(p.price, default=1) + 1
        heavy = big * commit_weight(p)
        by_station: dict[tuple[str, int], list] = defaultdict(list)
        by_port: dict[tuple[str, int], list] = defaultdict(list)
        by_slot: dict[int, list] = defaultdict(list)
        objective = []
        variables: list[tuple[str, int, object]] = []
        frozen_energy: dict[str, float] = defaultdict(float)
        for (rid, _, t), kw in p.previous_schedule.items():
            if t < first and rid in p.requests:
                frozen_energy[rid] += kw * dt
        for rid, r in p.requests.items():
            if len(r.candidate_ports) != 1 or r.port_lost:
                continue
            pid = r.candidate_ports[0]
            hi = min(r.vehicle_max_kw, p.ports[pid].max_power_kw)
            need = max(0.0, r.remaining_kwh - frozen_energy[rid])
            if is_leq(hi, 0, EPS_KW) or is_zero(need):
                continue
            energy = []
            for t in r.active_slots:
                if t < first or t >= p.T:
                    continue
                v = m.NumVar(0, hi, "")
                variables.append((r.station_id, t, v))
                by_station[r.station_id, t].append(v)
                by_port[pid, t].append(v)
                by_slot[t].append(v)
                energy.append(v)
                objective.append(v * (dt * p.price[t]))
            # Cam kết: phần còn phải cấp sau slot đóng băng; cứng thì chặn thiếu điện, hạ cấp thì phạt nặng.
            promise = min(need, max(0.0, r.commit_kwh - frozen_energy[rid]))
            gap = m.NumVar(0, need - promise if promise and not r.commit_soft else need, "")
            m.Add(m.Sum(energy) * dt + gap == need)
            objective.append(gap * (big * r.priority_weight))
            if promise and r.commit_soft:
                cg = m.NumVar(0, promise, "")
                m.Add(cg >= gap - (need - promise))
                objective.append(cg * heavy)
        for (pid, t), vs in by_port.items():
            m.Add(m.Sum(vs) <= p.ports[pid].max_power_kw)
        for (sid, t), vs in by_station.items():
            m.Add(m.Sum(vs) <= p.stations[sid].station_power_kw - frozen.get((sid, t), 0.0))
        for t, vs in by_slot.items():
            m.Add(m.Sum(vs) <= p.grid_cap(t))
        m.Minimize(m.Sum(objective))
        m.SetTimeLimit(ms)
        if variables and m.Solve() == m.OPTIMAL:
            used_lp = True
            for sid, t, v in variables:
                load[sid, t] += max(0.0, v.solution_value())
    seeded: dict[tuple[str, int], float] = defaultdict(float)
    for (_, pid, t), kw in seed.power.items():
        if t >= first:
            seeded[p.ports[pid].station_id, t] += kw
    caps = {sid: s.station_power_kw for sid, s in p.stations.items()}
    budgets = {sid: [0.0] * p.T for sid in p.stations}
    for t in range(p.T):
        if t < first:
            for sid in p.stations:
                budgets[sid][t] = frozen.get((sid, t), 0.0)
            continue
        base = {sid: min(caps[sid], seeded.get((sid, t), 0.0)) for sid in p.stations}
        spare = max(0.0, p.grid_cap(t) - sum(base.values()))
        room = {sid: max(0.0, caps[sid] - base[sid]) for sid in p.stations}
        want = {sid: min(room[sid], max(0.0, load.get((sid, t), 0.0) - base[sid])) for sid in p.stations}
        weights = want if sum(want.values()) > EPS_KW else room
        total = sum(weights.values())
        for sid in p.stations:
            budgets[sid][t] = base[sid] + (min(room[sid], spare * weights[sid] / total) if total > 0 else 0.0)
        # Bù sai số dấu phẩy động để tổng ngân sách không vượt trần cụm.
        over = sum(budgets[sid][t] for sid in p.stations) - p.grid_cap(t)
        for sid in p.stations:
            if over <= 0:
                break
            cut = min(over, budgets[sid][t] - base[sid])
            budgets[sid][t] -= cut
            over -= cut
    return budgets, used_lp


def _station_problem(p: NormProblem, sid: str, budget: list[float], time_ms: int) -> NormProblem:
    """Bài toán con của một trạm với ngân sách công suất từng slot do Master LP cấp."""
    station = p.stations[sid]
    requests = {rid: r for rid, r in p.requests.items() if r.station_id == sid}
    return replace(p, stations={sid: station}, ports={pid: p.ports[pid] for pid in station.port_ids},
                   requests=requests, skipped_results={}, source_requests={},
                   previous_schedule={k: v for k, v in p.previous_schedule.items() if k[0] in requests},
                   prior_on_slot={k: v for k, v in p.prior_on_slot.items() if k in requests},
                   grid_limit_kw=station.station_power_kw, grid_limit_by_slot=tuple(budget),
                   time_budget_ms=max(1, time_ms))


def _restrict(sol: Solution, sub: NormProblem) -> Solution:
    """Phần lịch của các xe thuộc bài toán con."""
    return Solution({rid: pid for rid, pid in sol.assign.items() if rid in sub.requests},
                    {k: kw for k, kw in sol.power.items() if k[0] in sub.requests},
                    SolverStatus.FALLBACK, Algorithm.LLF,
                    {rid: kwh for rid, kwh in sol.shortfall.items() if rid in sub.requests})


def _solve_station(sub: NormProblem, seed: Solution) -> Solution:
    """MILP cổng cố định cho trạm vừa sức, khởi đầu từ phần LLF của trạm; trạm lớn hoặc lỗi giữ LLF."""
    if not validate_solution(sub, seed).ok:
        seed = solve_llf(sub)
    if len(sub.requests) <= settings.STATION_MILP_LIMIT and sub.time_budget_ms > 50:
        try:
            sol = _optimize(sub, True, seed, Algorithm.MASTER_LP, single=True)
            if validate_solution(sub, sol, strict=sol.algorithm == Algorithm.MASTER_LP).ok:
                return sol
        except Exception as exc:  # Bài toán con lỗi không được làm hỏng cả cụm.
            LOG.info("Trạm %s: MILP lỗi, giữ LLF: %s", next(iter(sub.stations)), exc)
    return seed


def _solve_stations(subs: dict[str, NormProblem], seeds: dict[str, Solution]) -> dict[str, Solution]:
    """Giải các trạm song song bằng luồng (SCIP nhả GIL khi giải), trạm lớn trước."""
    order = sorted(subs, key=lambda sid: (-len(subs[sid].requests), sid))
    workers = max(1, min(settings.MASTER_LP_THREADS, len(order)))
    if workers == 1:
        return {sid: _solve_station(subs[sid], seeds[sid]) for sid in order}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {sid: pool.submit(copy_context().run, _solve_station, subs[sid], seeds[sid]) for sid in order}
        return {sid: future.result() for sid, future in futures.items()}


def solve_master_lp(problem: NormProblem, time_budget_ms: int | None = None) -> Solution:
    """MASTER_LP: gán cổng theo LLF, Master LP chia trần cụm cho từng trạm, giải các trạm song song.

    Sau lượt đầu, phần trần cụm còn trống ở mỗi slot được cấp thêm cho các trạm còn thiếu điện
    theo tỷ lệ điện thiếu (một lượt cân bằng lại theo giá nghẽn). Validator kiểm tra nghiệm ghép;
    nghiệm không hợp lệ hoặc không tốt hơn LLF thì trả LLF.
    """
    p = problem if time_budget_ms is None else replace(problem, time_budget_ms=time_budget_ms)
    start = perf_counter()
    end = start + 0.9 * p.time_budget_ms / 1000
    timings: dict[str, float] = {}
    seed = solve_llf(replace(p, time_budget_ms=max(1, p.time_budget_ms // 2)))
    timings["llf_seed"] = (perf_counter() - start) * 1000
    seed = replace(seed, stage_ms={}, status=SolverStatus.FALLBACK, algorithm=Algorithm.LLF)

    def keep_seed(reason: FallbackReason) -> Solution:
        timings["total"] = (perf_counter() - start) * 1000
        return replace(seed, fallback_reason=reason, stage_ms=timings)

    if end - perf_counter() < 0.3 * p.time_budget_ms / 1000:
        return keep_seed(FallbackReason.TIME_BUDGET_EXHAUSTED)
    q = fix_ports(p, seed)
    mark = perf_counter()
    budgets, used_lp = master_budgets(q, seed, mark + 0.25 * (end - mark))
    timings["master_lp" if used_lp else "master_seed_budget"] = (perf_counter() - mark) * 1000
    stations = sorted({r.station_id for r in q.requests.values()})
    if not stations:
        return keep_seed(FallbackReason.NONE)

    def round_ms(share: float) -> int:
        """Thời gian mỗi trạm khi các trạm chia đều số luồng."""
        rounds = -(-len(stations) // max(1, min(settings.MASTER_LP_THREADS, len(stations))))
        return int(share * (end - perf_counter()) * 1000 / rounds)

    mark = perf_counter()
    per_station = round_ms(0.6)
    subs = {sid: _station_problem(q, sid, budgets[sid], per_station) for sid in stations}
    results = _solve_stations(subs, {sid: _restrict(seed, sub) for sid, sub in subs.items()})
    timings["stations"] = (perf_counter() - mark) * 1000

    # Cân bằng lại: cấp phần trần cụm còn trống cho các trạm còn thiếu điện.
    used: dict[tuple[str, int], float] = defaultdict(float)
    for sid, sol in results.items():
        for (_, pid, t), kw in sol.power.items():
            used[sid, t] += kw
    short = {sid: sum(q.requests[rid].priority_weight * kwh for rid, kwh in sol.shortfall.items())
             for sid, sol in results.items()}
    needy = {sid: w for sid, w in short.items() if w > EPS_KWH}
    if needy and end - perf_counter() > 0.15 * p.time_budget_ms / 1000:
        mark = perf_counter()
        total = sum(needy.values())
        spare = [max(0.0, q.grid_cap(t) - sum(used[sid, t] for sid in stations)) for t in range(q.T)]
        extra_ms = round_ms(0.8)
        subs = {}
        for sid, w in needy.items():
            cap = q.stations[sid].station_power_kw
            budget = [used[sid, t] if t < q.first_mutable_slot else
                      max(0.0, min(cap, used[sid, t] + spare[t] * w / total) - 1e-9) for t in range(q.T)]
            subs[sid] = _station_problem(q, sid, budget, extra_ms)
        for sid, sol in _solve_stations(subs, {sid: results[sid] for sid in subs}).items():
            if _better(subs[sid], sol, results[sid]):
                results[sid] = sol
        timings["rebalance"] = (perf_counter() - mark) * 1000

    combined = Solution({}, {}, SolverStatus.FEASIBLE, Algorithm.MASTER_LP)
    for sol in results.values():
        combined.assign.update(sol.assign)
        combined.power.update(sol.power)
        combined.shortfall.update(sol.shortfall)
    for rid, r in p.requests.items():
        combined.shortfall.setdefault(rid, r.remaining_kwh)
    report = validate_solution(p, combined, strict=True)
    if not report.ok:
        LOG.info("Master LP: validator từ chối nghiệm ghép: %s", report.violations[:3])
        broken = any(v.code == "COMMITMENT" for v in report.violations)
        return keep_seed(FallbackReason.COMMITMENT_INFEASIBLE if broken else FallbackReason.SOLVER_ERROR)
    # Chỉ giữ LLF khi LLF tốt hơn hẳn; nghiệm ngang LLF (ví dụ cụm tải nhẹ, LLF đã đủ điện) vẫn là
    # nghiệm hợp lệ của Master LP, không gắn nhãn FALLBACK vì đây là đường mặc định của API (EV-N07).
    if _better(p, seed, combined):
        return keep_seed(FallbackReason.SEED_NOT_IMPROVED)
    timings["total"] = (perf_counter() - start) * 1000
    combined.stage_ms = timings
    return combined


def solve(problem: NormProblem) -> Solution:
    """Đường mặc định của API: Master LP (gán cổng LLF, chia ngân sách trạm, giải trạm song song).

    Chốt theo benchmark EV-N07 (11/12/2026, 22 kịch bản × TOU/FLAT, ai_engine/benchmark_real.json):
    trên 60 lượt cụm mà LP_MPC chạy đường riêng (≤ DECOMPOSE_THRESHOLD request), Master LP thiếu
    ít hơn ở 40 lượt, LP_MPC ở 9, chênh < 1 kWh ở 11; tổng thiếu 48.699 so với 68.622 kWh và tổng
    solve_ms 371 so với 534 s. LP_MPC và MILP_MPC vẫn chạy được qua /ai/benchmark.
    """
    # Có thể đổi cổng dự phòng trước khi xe bắt đầu sạc.
    changed = {}
    for rid,r in problem.requests.items():
        if r.status != "CHARGING" and r.port_lost and r.replacement_ports and not any(
            k[0]==rid and k[2]<problem.first_mutable_slot and not is_leq(v, 0, EPS_KW)
            for k,v in problem.previous_schedule.items()
        ):
            changed[rid] = replace(r,locked_port_id=None,port_lost=False,
                candidate_ports=r.replacement_ports,
                feasible_max_kw=min(r.vehicle_max_kw,max(problem.ports[j].max_power_kw for j in r.replacement_ports)))
    p = replace(problem,requests=problem.requests | changed) if changed else problem
    start = perf_counter()
    try:
        if p.time_budget_ms <= 1:
            raise TimeoutError("Ngân sách quá nhỏ để khởi tạo solver")
        return solve_master_lp(p)
    except Exception as exc:
        logging.getLogger(__name__).info("Dùng LLF: %s",exc)
        left = max(0,int(p.time_budget_ms-1000*(perf_counter()-start)))
        reason = (FallbackReason.TIME_BUDGET_EXHAUSTED if isinstance(exc, TimeoutError)
                  else FallbackReason.SOLVER_ERROR)
        mark = perf_counter()
        sol = solve_llf(replace(p,time_budget_ms=left))
        return replace(sol, status=SolverStatus.FALLBACK, fallback_reason=reason,
                       stage_ms={"main_solver": (mark-start)*1000, "fallback_llf": (perf_counter()-mark)*1000})
