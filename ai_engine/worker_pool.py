"""Pool tiến trình giải đã nạp sẵn OR-Tools, kill đúng worker quá hạn rồi sinh lại.

Trước đây mỗi lần /ai/optimize mở một tiến trình Python mới và import lại OR-Tools.
Pool giữ sẵn SOLVER_PROCESSES tiến trình; một lượt giải chỉ gửi payload qua pipe.
ProcessPoolExecutor không dừng được riêng một tác vụ đang chạy, nên pool tự quản lý
từng tiến trình: hết hạn thì kill tiến trình đó và sinh tiến trình thay thế ở nền.
"""

from __future__ import annotations

import atexit
import importlib
import logging
import multiprocessing as mp
import queue
import threading
from dataclasses import dataclass, field
from multiprocessing.connection import Connection
from time import perf_counter
from typing import Any

LOG = logging.getLogger(__name__)


def _worker_main(conn: Connection) -> None:
    """Vòng lặp trong tiến trình con: nhận (entry, payload), trả bytes JSON."""
    from .console import configure_console

    configure_console()
    # Nạp sẵn thư viện nặng để lượt giải đầu tiên không trả giá import. Chỉ để tăng tốc:
    # thiếu OR-Tools (vd. image test backend) thì bộ giải cần nó tự báo lỗi qua run_payload,
    # worker vẫn sống để nhánh hết thời gian/LLF dự phòng chạy đúng.
    try:
        from ortools.linear_solver import pywraplp  # noqa: F401
    except ImportError:
        LOG.warning("Worker optimize không nạp sẵn được OR-Tools")
    from .service import run_payload

    solvers: dict[str, Any] = {}
    while True:
        try:
            message = conn.recv()
        except (EOFError, OSError):
            return
        if message is None:
            return
        entry, payload = message
        if entry not in solvers:
            module, name = entry.split(":")
            solvers[entry] = getattr(importlib.import_module(module), name)
        conn.send_bytes(run_payload(payload, solvers[entry]))


@dataclass(eq=False)
class _Worker:
    process: Any
    conn: Connection
    tasks: int = 0
    started_at: float = field(default_factory=perf_counter)


class WorkerPool:
    """Pool cố định kích thước; an toàn khi nhiều thread của FastAPI gọi cùng lúc."""

    def __init__(self, size: int, max_tasks_per_worker: int = 500) -> None:
        if size < 1:
            raise ValueError("size phải >= 1")
        self.size = size
        self.max_tasks = max_tasks_per_worker
        self._ctx = mp.get_context("spawn")
        self._idle: queue.Queue[_Worker] = queue.Queue()
        self._all: set[_Worker] = set()
        self._lock = threading.Lock()
        self._closed = False
        for _ in range(size):
            self._idle.put(self._spawn())

    def _spawn(self) -> _Worker:
        parent, child = self._ctx.Pipe()
        process = self._ctx.Process(target=_worker_main, args=(child,), daemon=True,
                                    name="ai-engine-solver")
        process.start()
        child.close()
        worker = _Worker(process, parent)
        with self._lock:
            self._all.add(worker)
        return worker

    def _retire(self, worker: _Worker, replace: bool) -> None:
        """Kill tiến trình, rồi sinh tiến trình thay thế ở thread nền để không chặn request."""
        with self._lock:
            self._all.discard(worker)
        try:
            worker.process.kill()
            worker.process.join(timeout=5)
        finally:
            worker.conn.close()
        if replace and not self._closed:
            threading.Thread(target=lambda: self._idle.put(self._spawn()), daemon=True).start()

    def pids(self) -> list[int]:
        with self._lock:
            return sorted(w.process.pid for w in self._all if w.process.pid is not None)

    def run(self, entry: str, payload: bytes, timeout: float) -> bytes:
        """Chạy một lượt; TimeoutError khi quá hạn (worker bị kill), RuntimeError khi worker chết."""
        deadline = perf_counter() + max(0.0, timeout)
        try:
            worker = self._idle.get(timeout=max(0.0, deadline - perf_counter()))
        except queue.Empty:
            raise TimeoutError("Không có worker rảnh trước hạn") from None
        if not worker.process.is_alive():
            self._retire(worker, replace=True)
            raise RuntimeError("Worker đã dừng trước khi nhận việc")
        try:
            worker.conn.send((entry, payload))
            finished = worker.conn.poll(max(0.0, deadline - perf_counter()))
            raw = worker.conn.recv_bytes() if finished else None
        except (EOFError, OSError) as exc:
            self._retire(worker, replace=True)
            raise RuntimeError(f"Worker kết thúc bất thường: {type(exc).__name__}") from exc
        if raw is None:
            self._retire(worker, replace=True)
            raise TimeoutError("Worker optimize quá hạn và đã bị dừng")
        worker.tasks += 1
        if worker.tasks >= self.max_tasks:
            self._retire(worker, replace=True)
        else:
            self._idle.put(worker)
        return raw

    def close(self) -> None:
        self._closed = True
        with self._lock:
            workers = list(self._all)
        for worker in workers:
            try:
                worker.conn.send(None)
            except (OSError, BrokenPipeError):
                pass
            self._retire(worker, replace=False)


_POOL: WorkerPool | None = None
_POOL_LOCK = threading.Lock()


def get_pool(size: int) -> WorkerPool:
    """Pool dùng chung của tiến trình API, tạo khi cần lần đầu."""
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = WorkerPool(size)
            atexit.register(_POOL.close)
        return _POOL
