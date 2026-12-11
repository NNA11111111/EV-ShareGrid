"""Giám sát vận hành cho ADMIN (ticket 15, EV-T10): hàng đợi tối ưu và các lượt tối ưu.

- ``GET /api/v1/admin/jobs``: độ sâu hàng đợi theo cụm (job + outbox event) và danh sách job.
- ``GET /api/v1/admin/runs``: các lượt ``optimization_run`` (solve_ms, status, algorithm,
  n_requests, fallback, version) và thống kê gộp trên cùng bộ lọc.

Chỉ đọc DB, không gọi AI. Tách khỏi ``admin.py`` để giảm xung đột với các ticket khác.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.auth import AuthUser, require_roles
from backend.db import dict_cursor, transaction
from backend.errors import database_unavailable
from backend.clock import VN_TZ, vn_iso


router = APIRouter(prefix="/api/v1/admin", tags=["Admin Monitoring"])
ADMIN = require_roles("ADMIN")

JobStatus = Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED", "SUPERSEDED"]
RunStatus = Literal["OPTIMAL", "FEASIBLE", "FALLBACK", "INFEASIBLE", "ERROR"]


def _database_unavailable(exc: Exception) -> HTTPException:
    return database_unavailable("Không đọc được dữ liệu giám sát. Vui lòng thử lại sau.", exc)


def _read(query: Any) -> Any:
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            return query(cursor)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - mọi lỗi DB → 503 theo hợp đồng lỗi chung
        raise _database_unavailable(exc) from exc


def _runs(cursor: Any, cluster_id: int | None, status: str | None, algorithm: str | None, limit: int):
    where = ["(%(cluster_id)s::bigint IS NULL OR r.cluster_id = %(cluster_id)s)",
             "(%(status)s::text IS NULL OR r.status = %(status)s)",
             "(%(algorithm)s::text IS NULL OR r.algorithm = %(algorithm)s)",
             "r.scenario_id IS NULL"]
    params = {"cluster_id": cluster_id, "status": status, "algorithm": algorithm, "limit": limit}
    cursor.execute(
        f"""
        SELECT r.run_id, r.job_id, r.cluster_id, c.name AS cluster_name, r.algorithm, r.status, r.fallback_reason,
               r.trigger_type, r.solve_ms, r.n_requests, r.started_at, r.kpi_json,
               COALESCE((r.input_json ->> 'input_version')::bigint, j.target_version) AS version
        FROM optimization_run r
        LEFT JOIN grid_cluster c ON c.cluster_id = r.cluster_id
        LEFT JOIN optimization_job j ON j.job_id = r.job_id
        WHERE {' AND '.join(where)}
        ORDER BY r.started_at DESC, r.run_id DESC
        LIMIT %(limit)s
        """,
        params,
    )
    runs = [
        {
            "run_id": int(row["run_id"]),
            "job_id": int(row["job_id"]) if row["job_id"] is not None else None,
            "cluster_id": int(row["cluster_id"]) if row["cluster_id"] is not None else None,
            "cluster_name": row["cluster_name"],
            "version": int(row["version"]) if row["version"] is not None else None,
            "algorithm": row["algorithm"],
            "status": row["status"],
            "fallback": row["status"] == "FALLBACK",
            "fallback_reason": row["fallback_reason"],
            "trigger_type": row["trigger_type"],
            "solve_ms": int(row["solve_ms"]),
            "n_requests": int(row["n_requests"]),
            "kpi": row["kpi_json"],
            "started_at": vn_iso(row["started_at"]),
        }
        for row in cursor.fetchall()
    ]
    cursor.execute(
        f"""
        SELECT r.status, COUNT(*) AS runs, SUM(r.solve_ms) AS solve_ms, MAX(r.solve_ms) AS max_ms
        FROM optimization_run r
        WHERE {' AND '.join(where)}
        GROUP BY r.status
        """,
        params,
    )
    groups = cursor.fetchall()
    total = sum(int(row["runs"]) for row in groups)
    summary = {
        "total_runs": total,
        "fallback_count": sum(int(row["runs"]) for row in groups if row["status"] == "FALLBACK"),
        "avg_solve_ms": round(sum(int(row["solve_ms"]) for row in groups) / total, 1) if total else None,
        "max_solve_ms": max((int(row["max_ms"]) for row in groups), default=None),
        "by_status": {row["status"]: int(row["runs"]) for row in sorted(groups, key=lambda r: r["status"])},
    }
    return {"as_of": vn_iso(datetime.now(VN_TZ)), "count": len(runs), "runs": runs, "summary": summary}


@router.get("/runs")
def list_runs(
    cluster_id: int | None = Query(default=None, ge=1),
    status: RunStatus | None = None,
    algorithm: str | None = Query(default=None, max_length=50),
    limit: int = Query(default=50, ge=1, le=200),
    _admin: AuthUser = Depends(ADMIN),
):
    """Lượt tối ưu vận hành (không gồm lượt benchmark gắn ``scenario_id``), mới nhất trước."""
    return _read(lambda cursor: _runs(cursor, cluster_id, status, algorithm, limit))


@router.get("/jobs")
def list_jobs(
    cluster_id: int | None = Query(default=None, ge=1),
    status: JobStatus | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    _admin: AuthUser = Depends(ADMIN),
):
    """Hàng đợi theo cụm + job (mới nhất trước). Xem docstring ``_queue`` cho ý nghĩa các số."""
    return _read(lambda cursor: {
        "as_of": vn_iso(datetime.now(VN_TZ)),
        **_queue(cursor, cluster_id),
        **_jobs(cursor, cluster_id, status, limit),
    })


def _queue(cursor: Any, cluster_id: int | None) -> dict[str, Any]:
    """Độ sâu hàng đợi theo cụm.

    - ``queued_jobs``/``running_jobs``: job QUEUED (tối đa 1/cụm do gộp) và RUNNING.
    - ``failed_jobs``: job FAILED chưa được xếp lại (chưa có ``superseded_by_job_id``).
    - ``pending_events``/``retrying_events``/``dead_events``: outbox event PENDING (chưa có lịch
      phản ánh), FAILED (chờ thử lại), DEAD (hết lượt thử).
    - ``queue_depth`` = pending + retrying: số sự kiện còn chờ được tối ưu.
    """
    cursor.execute(
        """
        WITH job_counts AS (
            SELECT cluster_id,
                   COUNT(*) FILTER (WHERE status = 'QUEUED') AS queued_jobs,
                   COUNT(*) FILTER (WHERE status = 'RUNNING') AS running_jobs,
                   COUNT(*) FILTER (WHERE status = 'FAILED' AND superseded_by_job_id IS NULL) AS failed_jobs
            FROM optimization_job
            GROUP BY cluster_id
        ), event_counts AS (
            SELECT cluster_id,
                   COUNT(*) FILTER (WHERE status = 'PENDING') AS pending_events,
                   COUNT(*) FILTER (WHERE status = 'FAILED') AS retrying_events,
                   COUNT(*) FILTER (WHERE status = 'DEAD') AS dead_events,
                   MIN(created_at) FILTER (WHERE status IN ('PENDING', 'FAILED')) AS oldest_pending_at
            FROM outbox_event
            WHERE cluster_id IS NOT NULL
            GROUP BY cluster_id
        )
        SELECT c.cluster_id, c.name AS cluster_name, c.status AS cluster_status,
               COALESCE(j.queued_jobs, 0) AS queued_jobs,
               COALESCE(j.running_jobs, 0) AS running_jobs,
               COALESCE(j.failed_jobs, 0) AS failed_jobs,
               COALESCE(e.pending_events, 0) AS pending_events,
               COALESCE(e.retrying_events, 0) AS retrying_events,
               COALESCE(e.dead_events, 0) AS dead_events,
               e.oldest_pending_at
        FROM grid_cluster c
        LEFT JOIN job_counts j ON j.cluster_id = c.cluster_id
        LEFT JOIN event_counts e ON e.cluster_id = c.cluster_id
        WHERE %(cluster_id)s::bigint IS NULL OR c.cluster_id = %(cluster_id)s
        ORDER BY c.cluster_id
        """,
        {"cluster_id": cluster_id},
    )
    counters = ("queued_jobs", "running_jobs", "failed_jobs", "pending_events", "retrying_events", "dead_events")
    queue = []
    for row in cursor.fetchall():
        item = {
            "cluster_id": int(row["cluster_id"]),
            "cluster_name": row["cluster_name"],
            "cluster_status": row["cluster_status"],
            **{name: int(row[name]) for name in counters},
            "oldest_pending_at": vn_iso(row["oldest_pending_at"]),
        }
        item["queue_depth"] = item["pending_events"] + item["retrying_events"]
        queue.append(item)
    totals = {name: sum(item[name] for item in queue) for name in (*counters, "queue_depth")}
    return {"queue": queue, "totals": totals}


def _ms_between(start: datetime | None, end: datetime | None) -> int | None:
    if start is None or end is None:
        return None
    return int((end - start).total_seconds() * 1000)


def _jobs(cursor: Any, cluster_id: int | None, status: str | None, limit: int) -> dict[str, Any]:
    cursor.execute(
        """
        SELECT j.job_id, j.cluster_id, j.status, j.trigger_type, j.target_version,
               j.attempt_count, j.events_count, cardinality(j.request_ids) AS request_count,
               j.worker_id, j.lease_expires_at,
               (j.status = 'RUNNING' AND j.lease_expires_at < clock_timestamp()) AS lease_expired,
               j.error_code, j.error_message, j.superseded_by_job_id,
               j.queued_at, j.started_at, j.finished_at,
               CASE WHEN j.status = 'FAILED' THEN (
                   SELECT MIN(e.next_attempt_at) FROM outbox_event e
                   WHERE e.event_id = ANY(j.event_ids) AND e.status = 'FAILED'
               ) END AS retry_at
        FROM optimization_job j
        WHERE (%(cluster_id)s::bigint IS NULL OR j.cluster_id = %(cluster_id)s)
          AND (%(status)s::text IS NULL OR j.status = %(status)s)
        ORDER BY j.job_id DESC
        LIMIT %(limit)s
        """,
        {"cluster_id": cluster_id, "status": status, "limit": limit},
    )
    jobs = []
    for row in cursor.fetchall():
        failed = row["status"] == "FAILED"
        jobs.append({
            "job_id": int(row["job_id"]),
            "cluster_id": int(row["cluster_id"]) if row["cluster_id"] is not None else None,
            "status": row["status"],
            "trigger_type": row["trigger_type"],
            # QUEUED chưa được cấp version (target_version = 0).
            "version": int(row["target_version"]) if row["target_version"] else None,
            "attempt_count": int(row["attempt_count"] or 0),
            "events_count": int(row["events_count"] or 0),
            "request_count": int(row["request_count"] or 0),
            "worker_id": row["worker_id"],
            "lease_expires_at": vn_iso(row["lease_expires_at"]),
            "lease_expired": bool(row["lease_expired"]) if row["status"] == "RUNNING" else None,
            "error": {"code": row["error_code"], "message": row["error_message"]} if failed else None,
            "retry_at": vn_iso(row["retry_at"]),
            "superseded_by_job_id": row["superseded_by_job_id"],
            "queued_at": vn_iso(row["queued_at"]),
            "started_at": vn_iso(row["started_at"]),
            "finished_at": vn_iso(row["finished_at"]),
            "wait_ms": _ms_between(row["queued_at"], row["started_at"]),
            "run_ms": _ms_between(row["started_at"], row["finished_at"]),
        })
    return {"count": len(jobs), "jobs": jobs}
