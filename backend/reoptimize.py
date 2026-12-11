"""Tối ưu lại một cụm mà không giữ khóa trong lúc AI giải (ticket 08, EV-T07b, NEW-N09).

Interface: ``reoptimize_cluster(cluster_id, trigger_type=...) -> ReoptimizeOutcome``.
Không bao giờ ném lỗi của AI/DB ra ngoài. Từ ticket 10 route không gọi trực tiếp: route xếp
job (``backend.jobs.enqueue_optimization``), worker (``backend.worker``) gọi hàm này với lease.

Một lượt (mỗi lần thử) gồm ba bước, khóa ``pg_advisory_xact_lock(cluster_id)`` chỉ được
giữ trong hai transaction ngắn:

1. Khóa cụm → cấp ``input_version`` mới (``MAX(target_version) + 1``) cho job → dựng snapshot
   → commit (nhả khóa).
2. Gọi AI (không giữ kết nối/khóa).
3. Khóa cụm → nếu có job mới hơn đã COMPLETED hoặc còn RUNNING trong lease thì kết quả này
   cũ: job SUPERSEDED, không ghi gì (lượt mới hơn chứa dữ liệu mới hơn). Nếu job mới hơn
   đều FAILED/hết lease thì dữ liệu mới chưa ai xếp: thử lại từ bước 1 (tối đa
   ``max_attempts`` lần). Không có job mới hơn → ghi version (``save_schedule_version``).
   Input của cụm đổi sau khi chụp snapshot (``grid_cluster.input_seq`` khác, kiểm cả trước
   và sau khi ghi trong savepoint) → kết quả cũ: hoàn tác phần ghi, job SUPERSEDED; job QUEUED
   do route xếp cùng thay đổi đó sẽ giải lại trên dữ liệu mới (CLAUDE.md §8).

Worker hàng đợi (ticket 10) truyền ``lease`` (job đã claim): không tạo job mới, mỗi bước
dưới khóa kiểm fencing (job còn RUNNING, đúng ``worker_id`` + ``lease_token``); mất lease →
FAILED ``LEASE_LOST``, không ghi gì và không đụng trạng thái job (worker khác đang giữ).
Ở chế độ này, đánh dấu job FAILED là việc của worker (``backend.jobs.fail_job``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from ai_engine.schemas import OptimizeResponse
from backend import ai_contract
from backend.ai_contract import AIUpstreamError
from backend.db import transaction
from backend.jobs import JobLease, holds_lease, input_seq
from backend.clock import VN_TZ


logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
# Lease của job đồng bộ: hết hạn thì lượt cũ hơn không còn coi job này là "đang chạy".
LEASE_SECONDS = int(ai_contract.AI_TIMEOUT_SECONDS) + 30
WORKER_ID = "api-sync"

Solver = Callable[[Mapping[str, Any]], OptimizeResponse]


@dataclass(frozen=True)
class ReoptimizeOutcome:
    """Kết quả một lần tối ưu lại cụm.

    status: COMPLETED (đã ghi version ``input_version``), SUPERSEDED (kết quả cũ, lượt mới hơn
    lo phần ghi), FAILED (không ghi gì; ``code``/``reason`` nói vì sao).
    """

    status: str
    cluster_id: int
    trigger_type: str
    code: str | None = None
    reason: str | None = None
    job_id: int | None = None
    input_version: int | None = None
    run_id: int | None = None
    attempts: int = 0
    result: OptimizeResponse | None = None
    error: AIUpstreamError | None = None

    @property
    def solver_status(self) -> str | None:
        """OPTIMAL/FEASIBLE/... của lời giải AI (kể cả khi bị lượt mới hơn thay)."""
        return self.result.status.value if self.result is not None else None

    def to_api(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "code": self.code,
            "reason": self.reason,
            "solver_status": self.solver_status if self.status == "COMPLETED" else None,
            "version": self.input_version if self.status == "COMPLETED" else None,
            "job_id": self.job_id,
        }


class _SnapshotFailed(Exception):
    """Snapshot lỗi sau khi job đã được ghi; lỗi gốc ở ``__cause__``."""

    def __init__(self, job: tuple[int, int], version: int) -> None:
        super().__init__("snapshot failed")
        self.job, self.version = job, version


class _LeaseLost(Exception):
    """Job đã được worker khác nhận lại (lease hết hạn) hoặc không còn RUNNING."""


class _Abort(Exception):
    def __init__(self, code: str, reason: str, error: AIUpstreamError) -> None:
        super().__init__(reason)
        self.code, self.reason, self.error = code, reason, error


def _default_solver(snapshot: Mapping[str, Any]) -> OptimizeResponse:
    # Tra thuộc tính lúc gọi để test thay AI giả bằng monkeypatch ai_contract._call_ai.
    return ai_contract._call_ai(snapshot)


def _lock(cursor: Any, cluster_id: int) -> None:
    # Câu lệnh đầu tiên của transaction, trước khi đọc/cấp target_version.
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (cluster_id,))


def _next_version(cursor: Any, cluster_id: int) -> int:
    cursor.execute(
        "SELECT COALESCE(MAX(target_version), 0) + 1 FROM optimization_job WHERE cluster_id = %s",
        (cluster_id,),
    )
    return int(cursor.fetchone()[0])


def _open_job(cursor: Any, cluster_id: int, trigger_type: str, version: int) -> tuple[int, int]:
    cursor.execute(
        """
        INSERT INTO optimization_job (
            cluster_id, target_version, status, events_count, attempt_count,
            started_at, lease_expires_at, worker_id
        ) VALUES (%s, %s, 'RUNNING', 1, 1, CURRENT_TIMESTAMP,
                  CURRENT_TIMESTAMP + make_interval(secs => %s), %s)
        RETURNING job_id
        """,
        (cluster_id, version, LEASE_SECONDS, WORKER_ID),
    )
    job_id = int(cursor.fetchone()[0])
    cursor.execute(
        """
        INSERT INTO outbox_event (
            cluster_id, aggregate_type, aggregate_id, event_type, payload_json, dedupe_key
        ) VALUES (%s, 'OPTIMIZATION_JOB', %s, 'OPTIMIZATION_REQUESTED', %s::jsonb, %s)
        RETURNING event_id
        """,
        (
            cluster_id,
            job_id,
            ai_contract._json({
                "job_id": job_id, "cluster_id": cluster_id,
                "input_version": version, "trigger_type": trigger_type,
            }),
            f"optimization:{cluster_id}:{version}",
        ),
    )
    return job_id, int(cursor.fetchone()[0])


def _begin_attempt(
    cluster_id: int,
    trigger_type: str,
    job: tuple[int, int | None] | None,
    snapshot_time: datetime | None,
    lease: JobLease | None = None,
) -> tuple[tuple[int, int | None], int, dict[str, Any], int]:
    """Bước 1: dưới khóa cụm cấp version, dựng snapshot; commit nhả khóa.

    Trả thêm ``input_seq`` đọc **trước** khi dựng snapshot (thay đổi commit sau đó đều làm
    nó tăng). Snapshot lỗi vẫn commit job (để ``_mark_failed`` đánh dấu đúng job) rồi ném lại lỗi.
    """
    failure: Exception | None = None
    snapshot: dict[str, Any] = {}
    with transaction() as connection, connection.cursor() as cursor:
        _lock(cursor, cluster_id)
        if lease is not None and not holds_lease(cursor, lease):
            raise _LeaseLost()
        version = _next_version(cursor, cluster_id)
        if job is None:
            job = _open_job(cursor, cluster_id, trigger_type, version)
        else:
            cursor.execute(
                """
                UPDATE optimization_job
                SET target_version = %s, attempt_count = attempt_count + 1,
                    lease_expires_at = CURRENT_TIMESTAMP + make_interval(secs => %s)
                WHERE job_id = %s
                """,
                (version, LEASE_SECONDS, job[0]),
            )
        seq = input_seq(cursor, cluster_id)
        cursor.execute("SAVEPOINT reoptimize_snapshot")
        try:
            snapshot = ai_contract.build_cluster_snapshot(
                cursor, cluster_id, version, snapshot_time=snapshot_time or datetime.now(VN_TZ),
            )
        except Exception as exc:  # noqa: BLE001 - ném lại sau khi commit job
            cursor.execute("ROLLBACK TO SAVEPOINT reoptimize_snapshot")
            failure = exc
    if failure is not None:
        raise _SnapshotFailed(job, version) from failure
    return job, version, snapshot, seq


def _newer_jobs(cursor: Any, cluster_id: int, job_id: int, version: int) -> list[tuple[str, bool]]:
    cursor.execute(
        """
        SELECT status, COALESCE(lease_expires_at > CURRENT_TIMESTAMP, FALSE)
        FROM optimization_job
        WHERE cluster_id = %s AND job_id <> %s AND target_version > %s AND status <> 'QUEUED'
        """,
        (cluster_id, job_id, version),
    )
    return [(str(row[0]), bool(row[1])) for row in cursor.fetchall()]


def _finish_job(cursor: Any, job: tuple[int, int | None], status: str, event_status: str) -> None:
    cursor.execute(
        """
        UPDATE optimization_job
        SET status = %s, finished_at = CURRENT_TIMESTAMP, lease_expires_at = NULL
        WHERE job_id = %s
        """,
        (status, job[0]),
    )
    if job[1] is None:  # job của hàng đợi: event do route ghi, công bố qua trigger_event_ids
        return
    cursor.execute(
        """
        UPDATE outbox_event
        SET status = %s,
            published_at = CASE WHEN %s = 'PUBLISHED' THEN CURRENT_TIMESTAMP ELSE published_at END,
            attempts = attempts + 1
        WHERE event_id = %s
        """,
        (event_status, event_status, job[1]),
    )


def _publish_trigger(cursor: Any, trigger_event_ids: Iterable[int]) -> None:
    event_ids = [int(item) for item in trigger_event_ids]
    if event_ids:
        cursor.execute(
            """
            UPDATE outbox_event
            SET status = 'PUBLISHED', published_at = CURRENT_TIMESTAMP, next_attempt_at = NULL
            WHERE event_id = ANY(%s)
            """,
            (event_ids,),
        )


def _commit_attempt(
    *,
    cluster_id: int,
    job: tuple[int, int | None],
    version: int,
    snapshot: Mapping[str, Any],
    result: OptimizeResponse,
    trigger_type: str,
    new_request_ids: Iterable[int],
    trigger_event_ids: tuple[int, ...],
    seq: int,
    lease: JobLease | None = None,
) -> tuple[str, int | None]:
    """Bước 3: ghi kết quả nếu còn mới nhất.

    Trả ("COMPLETED", run_id) / ("SUPERSEDED"|"STALE"|"LEASE_LOST", None).
    """
    with transaction() as connection, connection.cursor() as cursor:
        _lock(cursor, cluster_id)
        if lease is not None and not holds_lease(cursor, lease):
            return "LEASE_LOST", None

        def superseded() -> tuple[str, None]:
            _finish_job(cursor, job, "SUPERSEDED", "PUBLISHED")
            _publish_trigger(cursor, trigger_event_ids)
            return "SUPERSEDED", None

        newer = _newer_jobs(cursor, cluster_id, job[0], version)
        if any(status == "COMPLETED" or (status == "RUNNING" and alive) for status, alive in newer):
            return superseded()
        if newer:
            return "STALE", None
        if input_seq(cursor, cluster_id) != seq:
            return superseded()
        cursor.execute("SAVEPOINT reoptimize_commit")
        run_id = ai_contract.save_schedule_version(
            cursor,
            cluster_id=cluster_id,
            job_id=job[0],
            input_version=version,
            snapshot=snapshot,
            ai_response=result,
            # NEW-N09: cùng mốc đã căn 15' của snapshot, không phải giờ thật.
            snapshot_time=datetime.fromisoformat(str(snapshot["snapshot_time"])),
            trigger_type=trigger_type,
            new_request_ids=new_request_ids,
        )
        cursor.execute(
            "UPDATE optimization_run SET input_json = input_json || %s::jsonb WHERE run_id = %s",
            (ai_contract._json({"job_id": job[0], "input_version": version, "input_seq": seq}), run_id),
        )
        # Route đổi input (hủy request…) commit trong lúc lượt này chờ khóa hàng: kiểm lại.
        if input_seq(cursor, cluster_id) != seq:
            cursor.execute("ROLLBACK TO SAVEPOINT reoptimize_commit")
            return superseded()
        _finish_job(cursor, job, "COMPLETED", "PUBLISHED")
        _publish_trigger(cursor, trigger_event_ids)
        return "COMPLETED", run_id


def _mark_failed(job: tuple[int, int | None] | None) -> None:
    if job is None:
        return
    try:
        with transaction() as connection, connection.cursor() as cursor:
            _finish_job(cursor, job, "FAILED", "FAILED")
    except Exception:  # noqa: BLE001 - lỗi ghi trạng thái job không được làm hỏng phản hồi
        logger.exception("Không ghi được trạng thái FAILED cho optimization_job %s", job[0])


def _classify(exc: Exception, stage: str) -> _Abort:
    if isinstance(exc, AIUpstreamError):
        code = "AI_UNAVAILABLE" if stage == "solve" and exc.status_code == 503 else (
            "AI_REJECTED" if stage == "solve" else "AI_RESULT_INVALID"
        )
        return _Abort(code, f"AI Engine không trả được lịch dùng được ({exc.detail}).", exc)
    if isinstance(exc, (ValueError, ValidationError)):
        if stage == "snapshot":
            return _Abort(
                "SNAPSHOT_INVALID",
                f"Không dựng được dữ liệu cụm để tối ưu: {exc}",
                AIUpstreamError(502, f"Could not build or save the AI schedule: {exc}"),
            )
        return _Abort(
            "SAVE_FAILED",
            f"Không lưu được lịch AI trả về: {exc}",
            AIUpstreamError(502, f"Could not build or save the AI schedule: {exc}"),
        )
    return _Abort(
        "INTERNAL_ERROR",
        f"Tối ưu lại cụm gặp lỗi {type(exc).__name__}.",
        AIUpstreamError(503, f"Optimization failed: {type(exc).__name__}"),
    )


_LEASE_LOST = {
    "code": "LEASE_LOST",
    "reason": "Job đã hết lease và được worker khác nhận lại; kết quả lượt này không được ghi.",
    "error": AIUpstreamError(503, "Optimization job lease was lost"),
}


def reoptimize_cluster(
    cluster_id: int,
    *,
    trigger_type: str = "NEW_BOOKING",
    new_request_ids: Iterable[int] = (),
    trigger_event_id: int | None = None,
    trigger_event_ids: Iterable[int] = (),
    snapshot_time: datetime | None = None,
    max_attempts: int = MAX_ATTEMPTS,
    solve: Solver | None = None,
    lease: JobLease | None = None,
) -> ReoptimizeOutcome:
    """Tối ưu lại cụm theo ba bước ở docstring module; không ném lỗi AI/DB.

    ``trigger_event_ids``: outbox event được PUBLISHED cùng transaction ghi lịch.
    ``lease``: job đã claim của worker (xem docstring module).
    """
    cluster_id = int(cluster_id)
    new_request_ids = tuple(int(item) for item in new_request_ids)
    event_ids = tuple(int(item) for item in trigger_event_ids) + (
        (int(trigger_event_id),) if trigger_event_id is not None else ()
    )
    solver = solve or _default_solver
    job: tuple[int, int | None] | None = (lease.job_id, None) if lease is not None else None
    version: int | None = None
    result: OptimizeResponse | None = None

    def outcome(status: str, attempts: int, **extra: Any) -> ReoptimizeOutcome:
        return ReoptimizeOutcome(
            status=status, cluster_id=cluster_id, trigger_type=trigger_type,
            job_id=job[0] if job else None, input_version=version, attempts=attempts,
            result=result, **extra,
        )

    attempt = 0
    while attempt < max(1, max_attempts):
        attempt += 1
        stage = "snapshot"
        try:
            job, version, snapshot, seq = _begin_attempt(cluster_id, trigger_type, job, snapshot_time, lease)
            stage = "solve"
            result = solver(snapshot)
            stage = "commit"
            verdict, run_id = _commit_attempt(
                cluster_id=cluster_id, job=job, version=version, snapshot=snapshot, result=result,
                trigger_type=trigger_type, new_request_ids=new_request_ids,
                trigger_event_ids=event_ids, seq=seq, lease=lease,
            )
        except _LeaseLost:
            return outcome("FAILED", attempt, **_LEASE_LOST)
        except Exception as exc:  # noqa: BLE001 - mọi lỗi thành outcome FAILED
            if isinstance(exc, _SnapshotFailed):
                job, version = exc.job, exc.version
                exc = exc.__cause__ or exc
            abort = _classify(exc, stage)
            if not isinstance(exc, (AIUpstreamError, ValueError, ValidationError)):
                logger.exception("Tối ưu lại cụm %s lỗi ở bước %s", cluster_id, stage)
            if lease is None:
                _mark_failed(job)
            return outcome("FAILED", attempt, code=abort.code, reason=abort.reason, error=abort.error)
        if verdict == "LEASE_LOST":
            return outcome("FAILED", attempt, **_LEASE_LOST)
        if verdict == "COMPLETED":
            return outcome("COMPLETED", attempt, run_id=run_id)
        if verdict == "SUPERSEDED":
            return outcome(
                "SUPERSEDED", attempt, code="SUPERSEDED",
                reason="Một lượt tối ưu mới hơn của cụm đã/đang cập nhật lịch; kết quả cũ không được ghi.",
            )
    if lease is None:
        _mark_failed(job)
    return outcome(
        "FAILED", attempt, code="STALE_RETRIES_EXHAUSTED",
        reason=f"Dữ liệu cụm thay đổi liên tục, đã thử {attempt} lần mà kết quả vẫn cũ.",
        error=AIUpstreamError(503, "Cluster input kept changing during optimization"),
    )


__all__ = [
    "MAX_ATTEMPTS",
    "ReoptimizeOutcome",
    "reoptimize_cluster",
]
