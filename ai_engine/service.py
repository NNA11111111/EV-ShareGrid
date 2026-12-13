"""Thực thi một snapshot: chuẩn hóa, giải, kiểm tra, dựng JSON và đo thời gian từng giai đoạn."""

import importlib
import logging
import sys
from time import perf_counter
from typing import Callable

from .baselines import SOLVERS, compute_kpi
from .explainer import build_all_results
from .normalizer import NormProblem, Solution, normalize, to_response_slots
from .optimizer_milp import solve, solve_lp, solve_master_lp, solve_milp
from .schemas import FallbackReason, KPI, OptimizeRequest, OptimizeResponse, RequestResult, SolverStatus
from .settings import DECOMPOSE_THRESHOLD
from .validator import safe_solve, validate_solution

Solver = Callable[[NormProblem], Solution]
ENGINES: dict[str, Solver] = dict(SOLVERS, MILP_MPC=solve_milp, LP_MPC=solve_lp, MASTER_LP=solve_master_lp)

FALLBACK_TEXT = {
    FallbackReason.THRESHOLD_EXCEEDED: f"số request vượt ngưỡng {DECOMPOSE_THRESHOLD} mà MILP giải kịp",
    FallbackReason.TIME_BUDGET_EXHAUSTED: "bộ giải chính hết ngân sách thời gian",
    FallbackReason.SEED_NOT_IMPROVED: "MILP không cải thiện được nghiệm ban đầu trong thời gian cho phép",
    FallbackReason.SOLVER_ERROR: "bộ giải chính gặp lỗi",
    FallbackReason.COMMITMENT_INFEASIBLE: "không có lịch nào giữ đủ mọi số kWh đã cam kết trong công suất hiện có",
}


def _ms(since: float) -> float:
    return (perf_counter() - since) * 1000


def failure(ms: float, reason: FallbackReason = FallbackReason.SOLVER_ERROR,
            stage_ms: dict[str, float] | None = None) -> OptimizeResponse:
    """Trả trạng thái lỗi, không công bố kết quả hoặc lịch chưa kiểm tra."""
    return OptimizeResponse(status="ERROR",algorithm=None,solve_ms=ms,fallback_reason=reason,
        stage_ms=stage_ms or {},
        kpi=KPI(total_shortfall_kwh=0,total_cost_vnd=0,peak_power_kw=0,on_time_rate=0,
                cap_violations=0,fairness=None),request_results=[],schedules=[])


def annotate_fallback(results: list[RequestResult], reason: FallbackReason) -> list[RequestResult]:
    """Ghi rõ lịch là FALLBACK và lý do thật vào lời giải thích của từng xe."""
    why = FALLBACK_TEXT.get(reason)
    if why is None:
        return results
    note = f" Lịch tạo bằng thuật toán dự phòng LLF vì {why}."
    return [r.model_copy(update={"explanation": r.explanation.rstrip() + note}) for r in results]


def evaluate(req: OptimizeRequest, solver: Solver = solve, asap: bool = False) -> OptimizeResponse:
    """Chuẩn hóa, giải, kiểm tra và chuyển nghiệm về JSON.

    solve_ms là tổng thời gian thực của cả lượt; stage_ms tách normalize, solve
    (gồm các giai đoạn bên trong bộ giải) và build (KPI, giải thích, JSON).
    """
    start=perf_counter()
    stages: dict[str, float] = {}
    p=normalize(req)
    stages["normalize"]=_ms(start)
    mark=perf_counter()
    if asap:
        sol=solver(p)
        report=validate_solution(p,sol)
        stages["solve"]=_ms(mark)
        if any(v.code not in {"STATION_CAP","GRID_CAP"} for v in report.violations):
            return failure(_ms(start), stage_ms=stages)
    else:
        sol,status,report=safe_solve(p,solver)
        stages["solve"]=_ms(mark)
        if not report.ok or status==SolverStatus.ERROR:
            return failure(_ms(start),sol.fallback_reason,{**stages,**sol.stage_ms})
    stages.update(sol.stage_ms)
    mark=perf_counter()
    results=build_all_results(p,sol)
    if sol.status==SolverStatus.FALLBACK:
        results=annotate_fallback(results,sol.fallback_reason)
    response=OptimizeResponse(status=sol.status,algorithm=sol.algorithm,solve_ms=0,
        fallback_reason=sol.fallback_reason,
        kpi=compute_kpi(p,sol).model_copy(update={"interruptions":report.interruptions,
                                                  "commitment_breaches":len(report.commitment_breaches)}),
        request_results=results,
        schedules=to_response_slots(p,((*key,kw) for key,kw in sol.power.items())))
    stages["build"]=_ms(mark)
    return response.model_copy(update={"solve_ms":_ms(start),"stage_ms":stages})


def run_payload(payload: bytes, solver: Solver) -> bytes:
    """Giải một snapshot JSON (bytes) và trả OptimizeResponse JSON; lỗi thì trả ERROR."""
    start=perf_counter()
    try:
        response=evaluate(OptimizeRequest.model_validate_json(payload),solver)
    except Exception:
        logging.exception("Lỗi tác vụ optimize")
        response=failure(_ms(start))
    return response.model_dump_json().encode("utf8")


if __name__ == "__main__":
    # Giữ cách gọi cũ: python -m ai_engine.service module:solver < {"snapshot": ...}
    import json

    from .console import configure_console

    configure_console()
    body=json.load(sys.stdin.buffer)
    module, name = sys.argv[1].split(":")
    snapshot=json.dumps(body["snapshot"]).encode("utf8")
    sys.stdout.buffer.write(run_payload(snapshot,getattr(importlib.import_module(module),name)))
