"""Benchmark Lab cho ADMIN (ticket 20, EV-K08 phần backend).

- ``GET /api/v1/admin/benchmark``: lịch sử đo từ bảng ``benchmark_result`` (lọc theo kịch bản,
  thuật toán). File ``benchmark_real.json`` chỉ là nguồn dự phòng khi bảng còn rỗng; trường
  ``source`` luôn ghi rõ dữ liệu đến từ đâu.
- ``GET /api/v1/admin/benchmark/scenarios``: kịch bản trong ``simulation_scenario`` + kịch bản có
  sẵn trong AI Engine chưa đăng ký, kèm cờ ``runnable``.
- ``POST /api/v1/admin/benchmark/run``: gọi ``/ai/benchmark`` có sẵn, lưu **đúng số AI trả về**
  vào ``benchmark_result`` (``repeat_no`` tăng dần theo kịch bản + thuật toán), gắn nhãn mô phỏng
  và ``code_version``; ghi ``audit_log`` trong cùng transaction.

Một kịch bản chạy được khi ``config_json`` có ``ai_scenario_id`` (file kịch bản của AI Engine) hoặc
``snapshot`` (OptimizeRequest lưu sẵn). Kịch bản chưa có trong DB được đăng ký ở lần chạy đầu tiên
thành công. Không giữ transaction DB trong lúc AI chạy.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from functools import lru_cache
from pathlib import Path
from statistics import fmean, pstdev
from typing import Annotated, Any

import httpx
import psycopg2
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StrictInt, StringConstraints, model_validator

from ai_engine.scenario_builder import aggregate_algorithm, load_catalog, read_table, scenario_snapshots
from ai_engine.schemas import Algorithm, BenchmarkResponse, OptimizeRequest
from backend import audit
from backend.auth import AuthUser, require_roles
from backend.db import dict_cursor, transaction
from backend.errors import api_error, database_unavailable
from backend.clock import vn_iso


router = APIRouter(prefix="/api/v1/admin", tags=["Admin Benchmark"])
ADMIN = require_roles("ADMIN")

DEFAULT_BENCHMARK_REPORT_PATH = "/app/ai_engine/benchmark_real.json"
AI_BENCHMARK_TIMEOUT_SECONDS = 120.0
# Kịch bản dựng sẵn trong ai_engine/data/scenarios/ (backend không đọc được thư mục đó).
KNOWN_AI_SCENARIOS = ("demo",)
REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIO_DATA_DIR = Path(os.getenv("BENCHMARK_DATA_DIR", str(REPO_ROOT / "data")))
AI_HEALTH_TIMEOUT_SECONDS = 3.0

ScenarioKey = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9_-]{1,50}$")]


def _database_unavailable(exc: Exception) -> HTTPException:
    return database_unavailable("Không truy cập được dữ liệu benchmark. Vui lòng thử lại sau.", exc)


@lru_cache(maxsize=1)
def _git_sha() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], cwd=REPO_ROOT,
                             capture_output=True, text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def code_version() -> str:
    """Phiên bản mã đã chạy: ``CODE_VERSION``/``GIT_SHA`` khi deploy, git SHA khi chạy từ repo."""
    for name in ("CODE_VERSION", "GIT_SHA"):
        value = os.getenv(name, "").strip()
        if value:
            return value[:50]
    return _git_sha() or "unknown"


class BenchmarkRunBody(BaseModel):
    """``scenario_id`` số = kịch bản trong DB; chuỗi = kịch bản AI Engine hoặc nhãn của ``snapshot``."""

    scenario_id: StrictInt | ScenarioKey = "inline"
    algorithms: list[Algorithm] = Field(min_length=1, max_length=len(Algorithm))
    repeats: int = Field(default=1, ge=1, le=5)
    seed: int | None = Field(default=None, ge=0, le=4294967295)
    snapshot: OptimizeRequest | None = None

    @model_validator(mode="after")
    def _consistent(self):
        if len(set(self.algorithms)) != len(self.algorithms):
            raise ValueError("algorithms không được trùng")
        if isinstance(self.scenario_id, int) and self.snapshot is not None:
            raise ValueError("kịch bản trong DB đã có dữ liệu; không gửi kèm snapshot")
        return self


def _scenario_file(active_requests: int | None) -> Path | None:
    if not active_requests:
        return None
    path = SCENARIO_DATA_DIR / f"scenario_{int(active_requests)}_requests.csv"
    return path if path.is_file() else None


@lru_cache(maxsize=8)
def _file_snapshots(path: str, mtime: float, label: str) -> dict[str, dict]:
    return scenario_snapshots(read_table(Path(path)), load_catalog(SCENARIO_DATA_DIR), label)


def _scenario_kind(config: dict | None, active_requests: int | None = None) -> tuple[bool, str | None]:
    config = config or {}
    if config.get("snapshot") is not None:
        return True, "SNAPSHOT"
    if config.get("ai_scenario_id"):
        return True, "AI_SCENARIO"
    if _scenario_file(active_requests) is not None:
        return True, "SCENARIO_FILE"
    return False, None


def _ai_algorithms() -> tuple[list[str], str]:
    contract = [algorithm.value for algorithm in Algorithm]
    ai_url = os.getenv("AI_URL", "").strip().rstrip("/")
    if not ai_url:
        return contract, "CONTRACT"
    try:
        response = httpx.get(f"{ai_url}/health", timeout=AI_HEALTH_TIMEOUT_SECONDS)
        names = response.json().get("algorithms") if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        names = None
    if not isinstance(names, list):
        return contract, "CONTRACT"
    return [name for name in contract if name in names], "AI_ENGINE"


def _resolve_db_scenario(scenario_id: int) -> dict:
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            cursor.execute("SELECT scenario_id, name, seed, active_requests, config_json FROM simulation_scenario "
                           "WHERE scenario_id = %s", (scenario_id,))
            row = cursor.fetchone()
    except Exception as exc:  # noqa: BLE001
        raise _database_unavailable(exc) from exc
    if row is None:
        raise api_error(404, "BENCHMARK_SCENARIO_NOT_FOUND", f"Không tìm thấy kịch bản {scenario_id}.",
                        {"scenario_id": scenario_id}, ["Chọn kịch bản từ GET /api/v1/admin/benchmark/scenarios."])
    runnable, _ = _scenario_kind(row["config_json"], row["active_requests"])
    if not runnable:
        raise api_error(409, "BENCHMARK_SCENARIO_NOT_RUNNABLE",
                        f"Kịch bản {scenario_id} chỉ có mô tả, chưa có dữ liệu đầu vào để chạy benchmark.",
                        {"scenario_id": scenario_id},
                        ["Chọn kịch bản có runnable = true."])
    return dict(row)


def _plan(body: BenchmarkRunBody) -> dict:
    """Xác định payload gửi AI và cách tìm/đăng ký kịch bản trong DB (chưa ghi gì)."""
    if isinstance(body.scenario_id, int):
        row = _resolve_db_scenario(body.scenario_id)
        config = row["config_json"] or {}
        snapshot = config.get("snapshot")
        if snapshot is None and not config.get("ai_scenario_id"):
            return {
                "scenario_id": row["scenario_id"],
                "seed": body.seed if body.seed is not None else (row["seed"] if row["seed"] is not None else 42),
                "ai_scenario_id": f"db-{row['scenario_id']}",
                "snapshot": None,
                "scenario_file": _scenario_file(row["active_requests"]),
            }
        return {
            "scenario_id": row["scenario_id"],
            "seed": body.seed if body.seed is not None else (row["seed"] if row["seed"] is not None else 42),
            "ai_scenario_id": f"db-{row['scenario_id']}" if snapshot is not None else config["ai_scenario_id"],
            "snapshot": snapshot,
        }
    if body.snapshot is None:
        if body.scenario_id == "inline":
            raise api_error(422, "BENCHMARK_INPUT_REQUIRED",
                            "Chọn một kịch bản có sẵn hoặc gửi kèm snapshot để chạy benchmark.")
        return {"scenario_id": None, "seed": 42 if body.seed is None else body.seed,
                "ai_scenario_id": body.scenario_id, "snapshot": None,
                "match": {"ai_scenario_id": body.scenario_id},
                "name": f"Kịch bản AI Engine '{body.scenario_id}'",
                "config": {"ai_scenario_id": body.scenario_id}}
    snapshot = body.snapshot.model_dump(mode="json")
    fingerprint = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    return {"scenario_id": None, "seed": 42 if body.seed is None else body.seed,
            "ai_scenario_id": body.scenario_id, "snapshot": snapshot,
            "match": {"snapshot_sha256": fingerprint},
            "name": f"Snapshot '{body.scenario_id}' ({len(body.snapshot.requests)} request)",
            "config": {"label": body.scenario_id, "snapshot_sha256": fingerprint, "snapshot": snapshot}}


def _call_ai(payload: dict) -> BenchmarkResponse:
    ai_url = os.getenv("AI_URL", "").strip().rstrip("/")
    if not ai_url:
        raise api_error(503, "AI_UNAVAILABLE", "Chưa cấu hình địa chỉ AI Engine (AI_URL).")
    try:
        response = httpx.post(f"{ai_url}/ai/benchmark", json=payload, timeout=AI_BENCHMARK_TIMEOUT_SECONDS)
    except httpx.TimeoutException as exc:
        raise api_error(503, "AI_TIMEOUT", "AI Engine chạy benchmark quá thời gian cho phép; chưa lưu kết quả nào.",
                        {"timeout_seconds": AI_BENCHMARK_TIMEOUT_SECONDS},
                        ["Giảm số thuật toán hoặc số lần lặp rồi chạy lại."]) from exc
    except httpx.RequestError as exc:
        raise api_error(503, "AI_UNAVAILABLE", "Không kết nối được AI Engine; chưa lưu kết quả nào.") from exc
    if response.status_code == 404:
        raise api_error(404, "BENCHMARK_SCENARIO_NOT_FOUND",
                        f"AI Engine không có kịch bản '{payload['scenario_id']}'.",
                        {"ai_scenario_id": payload["scenario_id"]})
    if response.status_code >= 400:
        raise api_error(502, "AI_BAD_RESPONSE", f"AI Engine trả lỗi HTTP {response.status_code}; chưa lưu kết quả nào.",
                        {"ai_status": response.status_code})
    try:
        return BenchmarkResponse.model_validate(response.json())
    except Exception as exc:  # noqa: BLE001
        raise api_error(502, "AI_BAD_RESPONSE", "AI Engine trả kết quả benchmark không hợp lệ; chưa lưu kết quả nào.") \
            from exc


def _lock_or_register(cursor: Any, plan: dict, n_requests: int) -> tuple[dict, bool]:
    if plan["scenario_id"] is not None:
        cursor.execute("SELECT scenario_id, name FROM simulation_scenario WHERE scenario_id = %s FOR UPDATE",
                       (plan["scenario_id"],))
        row = cursor.fetchone()
        if row is None:
            raise api_error(404, "BENCHMARK_SCENARIO_NOT_FOUND", f"Kịch bản {plan['scenario_id']} vừa bị xóa.")
        return dict(row), False
    match = json.dumps(plan["match"], sort_keys=True)
    # Khóa theo khóa nhận diện để hai lượt chạy đầu tiên cùng lúc không tạo hai kịch bản trùng.
    cursor.execute("SELECT pg_advisory_xact_lock(hashtext('benchmark_scenario:' || %s))", (match,))
    cursor.execute("SELECT scenario_id, name FROM simulation_scenario WHERE config_json @> %s::jsonb "
                   "ORDER BY scenario_id LIMIT 1 FOR UPDATE", (match,))
    row = cursor.fetchone()
    if row is not None:
        return dict(row), False
    cursor.execute(
        """
        INSERT INTO simulation_scenario (name, source_type, seed, registry_users, active_requests, config_json)
        VALUES (%s, 'SIMULATED', %s, NULL, %s, %s::jsonb)
        RETURNING scenario_id, name
        """,
        (plan["name"][:100], plan["seed"], n_requests, json.dumps(plan["config"], ensure_ascii=False)),
    )
    return dict(cursor.fetchone()), True


def _history_row(row: dict) -> dict:
    metrics = row["metrics_json"] or {}
    is_simulated = metrics.get("is_simulated")
    if is_simulated is None:
        is_simulated = (row.get("scenario_source_type") or "SIMULATED") != "REAL"
    return {
        "benchmark_id": row["benchmark_id"],
        "scenario_id": row["scenario_id"],
        "scenario_name": row.get("scenario_name"),
        "run_id": row["run_id"],
        "algorithm": row["algorithm"],
        "repeat_no": row["repeat_no"],
        "code_version": metrics.get("code_version"),
        "is_simulated": bool(is_simulated),
        "metrics_json": metrics,
        "measured_at": vn_iso(row["measured_at"]),
    }


def _single_snapshot_runs(result: BenchmarkResponse) -> tuple[list[dict], list[dict], int]:
    entries = []
    for run in result.results:
        outcome = run.result
        entries.append({
            "algorithm": run.algorithm.value,
            "repeat_index": run.repeat_index,
            "metrics": {
                "status": outcome.status.value,
                "algorithm": outcome.algorithm.value if outcome.algorithm else None,
                "requested_algorithm": run.algorithm.value,
                "fallback_reason": outcome.fallback_reason.value,
                "solve_ms": outcome.solve_ms,
                **outcome.kpi.model_dump(mode="json"),
                "n_requests": len(outcome.request_results),
                "active_requests": len(outcome.request_results),
            },
        })
    n_requests = len(result.results[0].result.request_results) if result.results else 0
    return entries, [s.model_dump(mode="json") for s in result.summary], n_requests


def _scenario_file_runs(plan: dict, body: BenchmarkRunBody) -> tuple[list[dict], list[dict], int]:
    path = plan["scenario_file"]
    snapshots = _file_snapshots(str(path), path.stat().st_mtime, plan["ai_scenario_id"])
    responses = {}
    for cluster_id, snapshot in snapshots.items():
        result = _call_ai({"scenario_id": f"{plan['ai_scenario_id']}-c{cluster_id}",
                           "algorithms": [a.value for a in body.algorithms], "seed": plan["seed"],
                           "repeats": body.repeats, "snapshot": snapshot})
        responses[cluster_id] = result.model_dump(mode="json")
    counts = {cluster_id: len(snapshot["requests"]) for cluster_id, snapshot in snapshots.items()}
    n_requests = sum(counts.values())
    entries = []
    summary = []
    for algorithm in body.algorithms:
        runs = []
        for repeat_index in range(body.repeats):
            picked = {
                cluster_id: {"results": [run for run in response["results"]
                                         if run["algorithm"] == algorithm.value
                                         and run["repeat_index"] == repeat_index]}
                for cluster_id, response in responses.items()
            }
            if any(not item["results"] for item in picked.values()):
                continue
            merged = aggregate_algorithm(picked, counts, algorithm.value)
            runs.append(merged)
            entries.append({
                "algorithm": algorithm.value,
                "repeat_index": repeat_index,
                "metrics": {
                    "status": merged["status"],
                    "algorithm": " + ".join(merged["actual_algorithms"]) or None,
                    "actual_algorithms": merged["actual_algorithms"],
                    "requested_algorithm": algorithm.value,
                    "fallback_reason": merged["fallback_reason"],
                    "solve_ms": merged["solve_ms"],
                    "solve_ms_max_cluster": merged["solve_ms_max_cluster"],
                    **(merged["kpi"] or {}),
                    "n_requests": n_requests,
                    "active_requests": n_requests,
                    "tariff": "TOU",
                    "scenario_file": path.name,
                    "cluster_results": merged["cluster_results"],
                },
            })
        if runs:
            statuses = {run["status"] for run in runs}
            times = [run["solve_ms"] for run in runs]
            summary.append({
                "algorithm": algorithm.value,
                "status": next(iter(statuses)) if len(statuses) == 1 else "MIXED",
                "actual_algorithms": sorted({name for run in runs for name in run["actual_algorithms"]}),
                "kpi": runs[-1]["kpi"],
                "solve_ms_mean": fmean(times),
                "solve_ms_std": pstdev(times),
            })
    return entries, summary, n_requests


@router.post("/benchmark/run")
def run_benchmark(body: BenchmarkRunBody, admin: AuthUser = Depends(ADMIN)):
    plan = _plan(body)
    if plan.get("scenario_file") is not None:
        entries, summary, n_requests = _scenario_file_runs(plan, body)
        result_seed, result_repeats, ai_scenario = plan["seed"], body.repeats, plan["ai_scenario_id"]
    else:
        ai_payload = {"scenario_id": plan["ai_scenario_id"], "algorithms": [a.value for a in body.algorithms],
                      "seed": plan["seed"], "repeats": body.repeats}
        if plan["snapshot"] is not None:
            ai_payload["snapshot"] = plan["snapshot"]
        result = _call_ai(ai_payload)
        entries, summary, n_requests = _single_snapshot_runs(result)
        result_seed, result_repeats, ai_scenario = result.seed, result.repeats, result.scenario_id
    not_implemented = [item["algorithm"] for item in summary if item["status"] == "NOT_IMPLEMENTED"]
    if not entries:
        raise api_error(409, "BENCHMARK_NO_RESULTS", "AI Engine không chạy được thuật toán nào đã chọn; không có gì để lưu.",
                        {"not_implemented": not_implemented}, ["Chọn thuật toán khác (xem GET /health của AI Engine)."])

    version = code_version()
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            scenario, created = _lock_or_register(cursor, plan, n_requests)
            scenario_id = scenario["scenario_id"]
            next_repeat: dict[str, int] = {}
            saved = []
            for entry in entries:
                algorithm = entry["algorithm"]
                if algorithm not in next_repeat:
                    cursor.execute("SELECT COALESCE(MAX(repeat_no), 0) AS last FROM benchmark_result "
                                   "WHERE scenario_id = %s AND algorithm = %s", (scenario_id, algorithm))
                    next_repeat[algorithm] = cursor.fetchone()["last"]
                next_repeat[algorithm] += 1
                metrics = {
                    **entry["metrics"],
                    "seed": result_seed,
                    "ai_scenario_id": ai_scenario,
                    "ai_repeat_index": entry["repeat_index"],
                    "code_version": version,
                    "source_type": "SIMULATED",
                    "is_simulated": True,
                }
                cursor.execute(
                    """
                    INSERT INTO benchmark_result (scenario_id, run_id, algorithm, repeat_no, metrics_json)
                    VALUES (%s, NULL, %s, %s, %s::jsonb)
                    RETURNING benchmark_id, scenario_id, run_id, algorithm, repeat_no, metrics_json, measured_at
                    """,
                    (scenario_id, algorithm, next_repeat[algorithm], json.dumps(metrics, ensure_ascii=False)),
                )
                saved.append(_history_row({**cursor.fetchone(), "scenario_name": scenario["name"]}))
            audit.record(cursor, admin, "BENCHMARK_RUN", "simulation_scenario", scenario_id, new={
                "scenario_created": created,
                "algorithms": [a.value for a in body.algorithms],
                "repeats": body.repeats,
                "seed": result_seed,
                "code_version": version,
                "benchmark_ids": [row["benchmark_id"] for row in saved],
            })
    except HTTPException:
        raise
    except psycopg2.errors.UniqueViolation as exc:
        raise api_error(409, "BENCHMARK_ID_CONFLICT",
                        "Mã kịch bản hoặc kết quả benchmark bị trùng với dữ liệu đã có. "
                        "Quản trị viên cần đồng bộ lại bộ đếm mã (migration 350) rồi chạy lại.",
                        {"constraint": getattr(exc.diag, "constraint_name", None)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise _database_unavailable(exc) from exc
    return {
        "scenario_id": scenario_id,
        "scenario_name": scenario["name"],
        "scenario_created": created,
        "code_version": version,
        "is_simulated": True,
        "seed": result_seed,
        "repeats": result_repeats,
        "not_implemented": not_implemented,
        "summary": summary,
        "results": saved,
    }


@router.get("/benchmark")
def get_benchmark(
    scenario_id: int | None = Query(default=None, gt=0),
    algorithm: Algorithm | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    _admin: AuthUser = Depends(ADMIN),
):
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            cursor.execute("SELECT EXISTS (SELECT 1 FROM benchmark_result) AS has_rows")
            has_rows = cursor.fetchone()["has_rows"]
            cursor.execute(
                """
                SELECT b.benchmark_id, b.scenario_id, b.run_id, b.algorithm, b.repeat_no, b.metrics_json,
                       b.measured_at, s.name AS scenario_name, s.source_type AS scenario_source_type
                FROM benchmark_result b LEFT JOIN simulation_scenario s ON s.scenario_id = b.scenario_id
                WHERE (%(scenario_id)s::bigint IS NULL OR b.scenario_id = %(scenario_id)s)
                  AND (%(algorithm)s::text IS NULL OR b.algorithm = %(algorithm)s)
                ORDER BY b.measured_at DESC, b.benchmark_id DESC
                LIMIT %(limit)s
                """,
                {"scenario_id": scenario_id, "algorithm": algorithm.value if algorithm else None, "limit": limit},
            )
            rows = cursor.fetchall()
    except Exception as exc:  # noqa: BLE001
        raise _database_unavailable(exc) from exc

    if not has_rows and scenario_id is None and algorithm is None:
        report_path = Path(os.getenv("BENCHMARK_REPORT_PATH") or DEFAULT_BENCHMARK_REPORT_PATH)
        if report_path.is_file():
            try:
                payload = json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise api_error(503, "BENCHMARK_REPORT_UNREADABLE",
                                "Bảng benchmark_result còn rỗng và không đọc được file benchmark_real.json.") from exc
            return {"source": "benchmark_real.json", "data": payload}
    return {"source": "benchmark_result", "count": len(rows), "results": [_history_row(row) for row in rows]}


@router.get("/benchmark/scenarios")
def list_scenarios(_admin: AuthUser = Depends(ADMIN)):
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT s.scenario_id, s.name, s.source_type, s.seed, s.registry_users, s.active_requests,
                       s.config_json, s.created_at,
                       COUNT(b.benchmark_id) AS result_count, MAX(b.measured_at) AS last_measured_at
                FROM simulation_scenario s LEFT JOIN benchmark_result b ON b.scenario_id = s.scenario_id
                GROUP BY s.scenario_id
                ORDER BY s.scenario_id
                """
            )
            rows = cursor.fetchall()
    except Exception as exc:  # noqa: BLE001
        raise _database_unavailable(exc) from exc

    data = []
    registered_ai = set()
    for row in rows:
        config = row["config_json"] or {}
        runnable, run_source = _scenario_kind(config, row["active_requests"])
        if run_source == "AI_SCENARIO":
            registered_ai.add(config["ai_scenario_id"])
        data.append({
            "scenario_id": row["scenario_id"],
            "name": row["name"],
            "source_type": row["source_type"],
            "is_simulated": (row["source_type"] or "SIMULATED") != "REAL",
            "seed": row["seed"],
            "registry_users": row["registry_users"],
            "active_requests": row["active_requests"],
            "runnable": runnable,
            "run_source": run_source,
            "ai_scenario_id": config.get("ai_scenario_id"),
            "result_count": row["result_count"],
            "last_measured_at": vn_iso(row["last_measured_at"]),
            "created_at": vn_iso(row["created_at"]),
        })
    for key in KNOWN_AI_SCENARIOS:
        if key not in registered_ai:
            data.append({
                "scenario_id": None, "name": f"Kịch bản AI Engine '{key}'", "source_type": "SIMULATED",
                "is_simulated": True, "seed": None, "registry_users": None, "active_requests": None,
                "runnable": True, "run_source": "AI_SCENARIO", "ai_scenario_id": key,
                "result_count": 0, "last_measured_at": None, "created_at": None,
            })
    algorithms, algorithms_source = _ai_algorithms()
    return {"count": len(data), "data": data, "algorithms": algorithms, "algorithms_source": algorithms_source}
