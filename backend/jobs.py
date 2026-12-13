"""Hàng đợi tối ưu lại cụm trên PostgreSQL (ticket 10, EV-T07c; ARCHITECTURE_REVIEW §1–§2).

Không có broker: bảng ``optimization_job`` chính là hàng đợi, ``outbox_event`` là bản ghi
bền của từng sự kiện cần tối ưu lại (ghi cùng transaction với thay đổi của người dùng).

- ``enqueue_optimization(cursor, cluster_id, trigger_type, ...)``: gọi **trong** transaction
  của route. Ghi outbox event (nếu chưa có) và gộp vào job QUEUED duy nhất của cụm
  (``ON CONFLICT (cluster_id) WHERE status = 'QUEUED'``). Trả ``job_id``.
- ``claim_job(worker_id)``: worker nhận một job bằng ``FOR UPDATE SKIP LOCKED``: job QUEUED
  hoặc RUNNING đã hết lease (worker cũ chết), và cụm không có job RUNNING còn lease. Đặt
  ``worker_id``, ``lease_token`` mới (fencing), ``lease_expires_at``.
- ``fail_job(lease, code, reason)``: chỉ khi còn giữ lease; event của job → FAILED với
  ``next_attempt_at`` theo backoff lũy thừa (hết ``MAX_EVENT_ATTEMPTS`` → DEAD).
- ``requeue_due_events()``: event FAILED đã tới hạn được gộp lại vào job QUEUED của cụm;
  job FAILED trỏ ``superseded_by_job_id`` tới job mới để ``GET /jobs/{id}`` đi theo.
- ``job_status_for_user(cursor, job_id, user_id)``: dữ liệu cho ``GET /api/v1/jobs/{id}``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from backend.db import transaction
from backend.clock import vn_iso


# Lease của một lần claim; ``reoptimize`` gia hạn mỗi lượt thử (timeout AI + biên).
LEASE_SECONDS = 45
# Backoff của event FAILED: base · 2^(attempts-1), tối đa MAX_BACKOFF_SECONDS.
RETRY_BASE_SECONDS = 5.0
MAX_BACKOFF_SECONDS = 300.0
MAX_EVENT_ATTEMPTS = 8
REQUEUE_BATCH = 100
ORPHAN_EVENT_GRACE_SECONDS = 600


@dataclass(frozen=True)
class JobLease:
    """Quyền ghi kết quả của một job: chỉ đúng (worker_id, token) mới được commit."""

    job_id: int
    worker_id: str
    token: str


@dataclass(frozen=True)
class ClaimedJob:
    lease: JobLease
    cluster_id: int
    trigger_type: str
    request_ids: tuple[int, ...]
    event_ids: tuple[int, ...]

    @property
    def job_id(self) -> int:
        return self.lease.job_id


def _value(row: Any, name: str, index: int) -> Any:
    return row[name] if isinstance(row, Mapping) else row[index]


def _upsert_queued_job(
    cursor: Any, cluster_id: int, trigger_type: str, request_ids: Iterable[int], event_id: int,
) -> int:
    # target_version = 0 khi chờ: version thật được cấp dưới khóa cụm lúc worker dựng snapshot.
    cursor.execute(
        """
        INSERT INTO optimization_job (
            cluster_id, target_version, status, trigger_type, request_ids, event_ids,
            events_count, attempt_count, queued_at
        ) VALUES (%s, 0, 'QUEUED', %s, %s::bigint[], ARRAY[%s]::bigint[], 1, 0, CURRENT_TIMESTAMP)
        ON CONFLICT (cluster_id) WHERE status = 'QUEUED' DO UPDATE SET
            events_count = optimization_job.events_count + 1,
            trigger_type = EXCLUDED.trigger_type,
            request_ids = ARRAY(
                SELECT DISTINCT item
                FROM unnest(optimization_job.request_ids || EXCLUDED.request_ids) AS item
                ORDER BY item
            ),
            event_ids = optimization_job.event_ids || EXCLUDED.event_ids
        RETURNING job_id
        """,
        (int(cluster_id), trigger_type, sorted({int(item) for item in request_ids}), int(event_id)),
    )
    return int(_value(cursor.fetchone(), "job_id", 0))


def bump_input_seq(cursor: Any, cluster_id: int) -> None:
    """Đánh dấu input của cụm vừa đổi (cùng transaction với thay đổi).

    Lượt tối ưu đang giải trên snapshot chụp trước đó sẽ bị loại khi commit (``backend.reoptimize``).
    """
    cursor.execute("UPDATE grid_cluster SET input_seq = input_seq + 1 WHERE cluster_id = %s", (int(cluster_id),))


def input_seq(cursor: Any, cluster_id: int) -> int:
    cursor.execute("SELECT input_seq FROM grid_cluster WHERE cluster_id = %s", (int(cluster_id),))
    row = cursor.fetchone()
    return int(_value(row, "input_seq", 0)) if row is not None else 0


def enqueue_optimization(
    cursor: Any,
    cluster_id: int,
    trigger_type: str,
    *,
    request_ids: Iterable[int] = (),
    event_id: int | None = None,
) -> int:
    """Xếp cụm vào hàng đợi tối ưu lại trong transaction của route; trả ``job_id``.

    ``event_id``: outbox event đã ghi (ví dụ NEW_BOOKING); không có thì ghi một event
    ``trigger_type`` cho cụm. Event được PUBLISHED khi một lượt chứa nó ghi lịch.
    Tăng ``grid_cluster.input_seq``: lượt đang giải trên dữ liệu cũ sẽ không được commit.
    """
    request_ids = tuple(sorted({int(item) for item in request_ids}))
    bump_input_seq(cursor, cluster_id)
    if event_id is None:
        cursor.execute(
            """
            INSERT INTO outbox_event (
                cluster_id, aggregate_type, aggregate_id, event_type, payload_json
            ) VALUES (%s, 'GRID_CLUSTER', %s, %s, %s::jsonb)
            RETURNING event_id
            """,
            (
                int(cluster_id), int(cluster_id), trigger_type,
                json.dumps({"cluster_id": int(cluster_id), "trigger_type": trigger_type,
                            "request_ids": list(request_ids)}),
            ),
        )
        event_id = int(_value(cursor.fetchone(), "event_id", 0))
    return _upsert_queued_job(cursor, int(cluster_id), trigger_type, request_ids, int(event_id))


def queued_fields(job_id: int) -> dict[str, Any]:
    """Trường gắn vào phản hồi route sau khi đã xếp job.

    Giữ hình dạng ``{optimization_status, reoptimize: {...}}`` cũ (ticket 08) để FE không gãy;
    kết quả thật đọc qua ``GET /api/v1/jobs/{job_id}`` (USER) hoặc bảng optimization_job.
    """
    return {
        "optimization_status": None,
        "job_id": job_id,
        "reoptimize": {
            "status": "QUEUED", "code": None, "reason": None,
            "solver_status": None, "version": None, "job_id": job_id,
        },
    }


def claim_job(worker_id: str, *, lease_seconds: float = LEASE_SECONDS) -> ClaimedJob | None:
    """Nhận một job (QUEUED, hoặc RUNNING hết lease) cho ``worker_id``; commit ngay."""
    token = uuid.uuid4().hex
    with transaction() as connection, connection.cursor() as cursor:
        cursor.execute(
            """
            WITH candidate AS (
                SELECT j.job_id
                FROM optimization_job j
                WHERE (j.status = 'QUEUED'
                       OR (j.status = 'RUNNING' AND j.lease_expires_at < clock_timestamp()))
                  AND NOT EXISTS (
                      SELECT 1 FROM optimization_job r
                      WHERE r.cluster_id = j.cluster_id AND r.job_id <> j.job_id
                        AND r.status = 'RUNNING' AND r.lease_expires_at >= clock_timestamp()
                  )
                ORDER BY j.queued_at, j.job_id
                FOR UPDATE OF j SKIP LOCKED
                LIMIT 1
            )
            UPDATE optimization_job j
            SET status = 'RUNNING', worker_id = %s, lease_token = %s,
                started_at = clock_timestamp(),
                lease_expires_at = clock_timestamp() + make_interval(secs => %s),
                error_code = NULL, error_message = NULL
            FROM candidate
            WHERE j.job_id = candidate.job_id
            RETURNING j.job_id, j.cluster_id, j.trigger_type, j.request_ids, j.event_ids
            """,
            (worker_id, token, float(lease_seconds)),
        )
        row = cursor.fetchone()
    if row is None:
        return None
    return ClaimedJob(
        lease=JobLease(int(row[0]), worker_id, token),
        cluster_id=int(row[1]),
        trigger_type=row[2] or "PERIODIC",
        request_ids=tuple(int(item) for item in (row[3] or ())),
        event_ids=tuple(int(item) for item in (row[4] or ())),
    )


def holds_lease(cursor: Any, lease: JobLease) -> bool:
    """Fencing: job còn RUNNING và còn thuộc đúng lần claim này (khóa hàng tới hết transaction)."""
    cursor.execute(
        """
        SELECT 1 FROM optimization_job
        WHERE job_id = %s AND status = 'RUNNING' AND worker_id = %s AND lease_token = %s
        FOR UPDATE
        """,
        (lease.job_id, lease.worker_id, lease.token),
    )
    return cursor.fetchone() is not None


def fail_job(
    lease: JobLease, code: str | None, reason: str | None, *,
    retry_base_seconds: float | None = None,
) -> bool:
    """Job FAILED (nếu còn lease); event của job FAILED + hẹn thử lại. Trả False nếu mất lease."""
    base = RETRY_BASE_SECONDS if retry_base_seconds is None else float(retry_base_seconds)
    with transaction() as connection, connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE optimization_job
            SET status = 'FAILED', finished_at = clock_timestamp(), lease_expires_at = NULL,
                error_code = %s, error_message = %s
            WHERE job_id = %s AND status = 'RUNNING' AND worker_id = %s AND lease_token = %s
            RETURNING event_ids
            """,
            (code, reason, lease.job_id, lease.worker_id, lease.token),
        )
        row = cursor.fetchone()
        if row is None:
            return False
        cursor.execute(
            """
            UPDATE outbox_event
            SET attempts = attempts + 1,
                last_error = %s,
                status = CASE WHEN attempts + 1 >= %s THEN 'DEAD' ELSE 'FAILED' END,
                next_attempt_at = CASE WHEN attempts + 1 >= %s THEN NULL ELSE clock_timestamp()
                    + make_interval(secs => LEAST(%s, %s * power(2, attempts))) END
            WHERE event_id = ANY(%s) AND status IN ('PENDING', 'FAILED')
            """,
            (
                f"{code}: {reason}" if code else reason,
                MAX_EVENT_ATTEMPTS, MAX_EVENT_ATTEMPTS, MAX_BACKOFF_SECONDS, base,
                list(row[0] or ()),
            ),
        )
    return True


def mark_superseded_by_newer(job_id: int) -> None:
    """Job SUPERSEDED trỏ tới job mới hơn của cụm (đã COMPLETED hoặc đang chạy), nếu không có thì
    tới job QUEUED (input đổi trong lúc giải: job xếp sau sẽ giải lại)."""
    with transaction() as connection, connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE optimization_job j
            SET superseded_by_job_id = (
                SELECT n.job_id FROM optimization_job n
                WHERE n.cluster_id = j.cluster_id AND n.job_id <> j.job_id
                  AND ((n.target_version > j.target_version AND n.status IN ('COMPLETED', 'RUNNING'))
                       OR n.status = 'QUEUED')
                ORDER BY (n.status = 'QUEUED'), n.target_version DESC LIMIT 1
            )
            WHERE j.job_id = %s AND j.status = 'SUPERSEDED' AND j.superseded_by_job_id IS NULL
            """,
            (job_id,),
        )


def requeue_due_events(*, limit: int = REQUEUE_BATCH) -> int:
    """Gộp event FAILED đã tới hạn thử lại vào job QUEUED của cụm. Trả số event đã xếp lại.

    Event FAILED không có ``next_attempt_at`` (ghi trước migration 100) coi như tới hạn.
    """
    count = 0
    with transaction() as connection, connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT event_id, cluster_id, event_type, payload_json
            FROM outbox_event e
            WHERE e.cluster_id IS NOT NULL
              AND (
                (e.status = 'FAILED' AND COALESCE(e.next_attempt_at, e.created_at) <= clock_timestamp())
                OR (
                  e.status = 'PENDING'
                  AND e.created_at <= clock_timestamp() - %s * INTERVAL '1 second'
                  AND NOT EXISTS (
                    SELECT 1 FROM optimization_job j
                    WHERE j.status IN ('QUEUED', 'RUNNING') AND e.event_id = ANY(j.event_ids)
                  )
                )
              )
            ORDER BY e.event_id
            FOR UPDATE OF e SKIP LOCKED
            LIMIT %s
            """,
            (float(ORPHAN_EVENT_GRACE_SECONDS), int(limit)),
        )
        for event_id, cluster_id, event_type, payload in cursor.fetchall():
            payload = payload or {}
            request_ids = list(payload.get("request_ids") or ())
            if payload.get("request_id") is not None:
                request_ids.append(payload["request_id"])
            job_id = _upsert_queued_job(cursor, int(cluster_id), str(event_type), request_ids, int(event_id))
            cursor.execute(
                "UPDATE outbox_event SET status = 'PENDING', next_attempt_at = NULL WHERE event_id = %s",
                (event_id,),
            )
            cursor.execute(
                """
                UPDATE optimization_job SET superseded_by_job_id = %s
                WHERE status = 'FAILED' AND superseded_by_job_id IS NULL AND job_id <> %s
                  AND %s = ANY(event_ids)
                """,
                (job_id, job_id, event_id),
            )
            count += 1
    return count


def job_for_request(cursor: Any, request_id: int) -> int | None:
    """Job đầu tiên đã nhận request (để gửi lại cùng idempotency key trả cùng ``job_id``)."""
    cursor.execute(
        "SELECT MIN(job_id) FROM optimization_job WHERE request_ids @> ARRAY[%s]::bigint[]",
        (int(request_id),),
    )
    row = cursor.fetchone()
    value = _value(row, "min", 0) if row is not None else None
    return int(value) if value is not None else None


_JOB_COLUMNS = (
    "job_id", "cluster_id", "status", "target_version", "attempt_count", "events_count",
    "request_ids", "event_ids", "error_code", "error_message", "superseded_by_job_id",
    "queued_at", "started_at", "finished_at",
)


def _load_job(cursor: Any, job_id: int) -> dict[str, Any] | None:
    cursor.execute(
        f"SELECT {', '.join(_JOB_COLUMNS)} FROM optimization_job WHERE job_id = %s",
        (int(job_id),),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    return {name: _value(row, name, index) for index, name in enumerate(_JOB_COLUMNS)}


def job_status_for_user(cursor: Any, job_id: int, user_id: int) -> dict[str, Any] | None:
    """Trạng thái job cho chủ một request trong job; None nếu không có/không thuộc người dùng.

    Job bị thay (SUPERSEDED, hoặc FAILED đã được xếp lại) được đi theo ``superseded_by_job_id``
    tới job hiện hành: ``status`` là trạng thái của job đó, ``current_job_id`` là id của nó.
    """
    job = _load_job(cursor, job_id)
    if job is None:
        return None
    cursor.execute(
        """
        SELECT request_id, status FROM charging_request
        WHERE request_id = ANY(%s) AND user_id = %s
        ORDER BY request_id
        """,
        (list(job["request_ids"] or ()), int(user_id)),
    )
    mine = [
        {"request_id": int(_value(row, "request_id", 0)), "status": _value(row, "status", 1)}
        for row in cursor.fetchall()
    ]
    if not mine:
        return None
    current = job
    seen = {current["job_id"]}
    while current["superseded_by_job_id"] is not None and current["superseded_by_job_id"] not in seen:
        following = _load_job(cursor, current["superseded_by_job_id"])
        if following is None:
            break
        current = following
        seen.add(current["job_id"])

    retry_at = None
    if current["status"] == "FAILED":
        cursor.execute(
            "SELECT MIN(next_attempt_at) FROM outbox_event WHERE event_id = ANY(%s) AND status = 'FAILED'",
            (list(current["event_ids"] or ()),),
        )
        row = cursor.fetchone()
        retry_at = _value(row, "min", 0) if row is not None else None
    error = None
    if current["status"] == "FAILED":
        error = {"code": current["error_code"], "message": current["error_message"]}
    return {
        "job_id": int(job["job_id"]),
        "current_job_id": int(current["job_id"]),
        "cluster_id": int(current["cluster_id"]),
        "status": current["status"],
        "request_id": mine[0]["request_id"],
        "requests": mine,
        "version": int(current["target_version"]) if current["status"] == "COMPLETED" else None,
        "attempt_count": int(current["attempt_count"] or 0),
        "events_count": int(current["events_count"] or 0),
        "error": error,
        "retry_at": vn_iso(retry_at),
        "queued_at": vn_iso(current["queued_at"]),
        "started_at": vn_iso(current["started_at"]),
        "finished_at": vn_iso(current["finished_at"]),
    }


__all__ = [
    "ClaimedJob",
    "JobLease",
    "claim_job",
    "enqueue_optimization",
    "fail_job",
    "holds_lease",
    "job_for_request",
    "job_status_for_user",
    "mark_superseded_by_newer",
    "queued_fields",
    "requeue_due_events",
]
