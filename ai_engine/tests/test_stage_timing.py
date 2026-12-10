"""EV-N02: solve_ms là thời gian thực, stage_ms tách từng giai đoạn, FALLBACK có lý do trong giải thích."""

import json
from pathlib import Path

from ai_engine.optimizer_milp import solve_milp
from ai_engine.schemas import OptimizeRequest
from ai_engine.service import evaluate


def sample() -> OptimizeRequest:
    data = json.loads((Path(__file__).resolve().parents[1] / "samples/input_snapshot.json").read_bytes())
    return OptimizeRequest.model_validate(data)


def test_milp_reports_each_stage() -> None:
    out = evaluate(sample(), solve_milp)
    assert out.algorithm in ("MILP_MPC", "LLF")
    stages = out.stage_ms
    assert {"normalize", "solve", "build", "llf_seed", "model_build", "milp_shortfall"} <= set(stages)
    assert all(v >= 0 for v in stages.values())
    # Các phần nằm trong tổng thời gian thực của lượt.
    assert stages["normalize"] + stages["solve"] + stages["build"] <= out.solve_ms + 1e-6


def test_threshold_fallback_is_explained(monkeypatch) -> None:
    from ai_engine import optimizer_milp

    monkeypatch.setattr(optimizer_milp, "DECOMPOSE_THRESHOLD", 0)
    out = evaluate(sample(), optimizer_milp.solve)
    assert (out.status, out.algorithm, out.fallback_reason) == ("FALLBACK", "LLF", "THRESHOLD_EXCEEDED")
    assert "llf" in out.stage_ms
    for result in out.request_results:
        assert "Lịch tạo bằng thuật toán dự phòng LLF vì số request vượt ngưỡng" in result.explanation
