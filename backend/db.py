"""Database connection configuration shared by the backend routes.

`connect()` lends a connection from a process-wide psycopg2 ThreadedConnectionPool.
The returned object behaves like a psycopg2 connection (`cursor()`, `commit()`,
`rollback()`, `with connection:` commits or rolls back), and `close()` hands the
real connection back to the pool instead of closing it. Pool size comes from
DB_POOL_MINCONN / DB_POOL_MAXCONN; DB_POOL_TIMEOUT_SECONDS bounds how long a
caller waits when every connection is lent out.
"""

from __future__ import annotations

import collections
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


class DatabaseConfigurationError(RuntimeError):
    """Raised when the backend has no database credentials configured."""


class DatabasePoolExhaustedError(RuntimeError):
    """Raised when no pooled connection frees up within DB_POOL_TIMEOUT_SECONDS."""


def _connection_kwargs() -> dict[str, Any]:
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        return {"dsn": database_url}

    password = os.getenv("POSTGRES_PASSWORD")
    if not password:
        raise DatabaseConfigurationError(
            "Set DATABASE_URL or POSTGRES_PASSWORD before starting the backend"
        )
    return {
        "dbname": os.getenv("POSTGRES_DB", "ev_sharegrid"),
        "user": os.getenv("POSTGRES_USER", "postgres"),
        "password": password,
        "host": os.getenv("POSTGRES_HOST", "localhost"),
        "port": int(os.getenv("POSTGRES_PORT", "5432")),
    }


def _env_int(name: str, default: int, minimum: int) -> int:
    raw = os.getenv(name, "").strip()
    return max(minimum, int(raw)) if raw else default


class _Pool:
    """ThreadedConnectionPool plus a semaphore so callers wait instead of failing at once."""

    def __init__(self, kwargs: dict[str, Any], minconn: int, maxconn: int, timeout: float) -> None:
        from psycopg2.pool import ThreadedConnectionPool

        self.pool = ThreadedConnectionPool(minconn, maxconn, **kwargs)
        self.slots = threading.BoundedSemaphore(maxconn)
        self.maxconn = maxconn
        self.timeout = timeout
        # Connections from proxies collected by the GC without close(); returned on the next borrow.
        self.orphans: collections.deque[Any] = collections.deque()

    def borrow(self) -> Any:
        self._return_orphans()
        if not self.slots.acquire(timeout=self.timeout):
            raise DatabasePoolExhaustedError(
                f"No database connection free within {self.timeout:g}s (DB_POOL_MAXCONN={self.maxconn})"
            )
        try:
            return self.pool.getconn()
        except BaseException:
            self.slots.release()
            raise

    def give_back(self, raw: Any) -> None:
        try:
            if not raw.closed and raw.autocommit:
                raw.autocommit = False
            self.pool.putconn(raw, close=bool(raw.closed))
        except Exception:
            # Pool already closed (configuration changed) or a broken connection: drop it.
            if not raw.closed:
                raw.close()
        finally:
            self.slots.release()

    def _return_orphans(self) -> None:
        while self.orphans:
            self.give_back(self.orphans.popleft())

    def close(self) -> None:
        self._return_orphans()
        self.pool.closeall()


class PooledConnection:
    """Proxy for a pooled psycopg2 connection; close() returns it to the pool."""

    def __init__(self, pool: _Pool, raw: Any) -> None:
        self._pool = pool
        self._raw: Any = raw

    def __getattr__(self, name: str) -> Any:
        raw = self.__dict__.get("_raw")
        if raw is None:
            raise AttributeError(f"connection already returned to the pool ({name})")
        return getattr(raw, name)

    def __enter__(self) -> PooledConnection:
        self._raw.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return self._raw.__exit__(exc_type, exc, tb)

    @property
    def closed(self) -> int:
        return 1 if self._raw is None else self._raw.closed

    def close(self) -> None:
        raw, self._raw = self._raw, None
        if raw is not None:
            self._pool.give_back(raw)

    def __del__(self) -> None:
        # Never touch locks from the GC: queue the connection for the next borrow.
        raw = self.__dict__.get("_raw")
        if raw is not None:
            self._raw = None
            self._pool.orphans.append(raw)


_pool_lock = threading.Lock()
_pool: _Pool | None = None
_pool_key: tuple[Any, ...] | None = None


def _current_pool() -> _Pool:
    global _pool, _pool_key
    kwargs = _connection_kwargs()
    maxconn = _env_int("DB_POOL_MAXCONN", 10, 1)
    minconn = min(_env_int("DB_POOL_MINCONN", 1, 0), maxconn)
    timeout = float(os.getenv("DB_POOL_TIMEOUT_SECONDS", "").strip() or 10)
    key = (tuple(sorted(kwargs.items())), minconn, maxconn, timeout)
    with _pool_lock:
        if _pool is None or _pool_key != key:
            old, _pool, _pool_key = _pool, None, None
            if old is not None:
                old.close()
            _pool, _pool_key = _Pool(kwargs, minconn, maxconn, timeout), key
        return _pool


def connect() -> Any:
    """Borrow a pooled connection (DATABASE_URL or POSTGRES_*); close() returns it."""
    pool = _current_pool()
    return PooledConnection(pool, pool.borrow())


def close_pool() -> None:
    """Close every pooled connection (shutdown, tests); the next connect() builds a new pool."""
    global _pool, _pool_key
    with _pool_lock:
        old, _pool, _pool_key = _pool, None, None
    if old is not None:
        old.close()


@contextmanager
def transaction() -> Iterator[Any]:
    """Unit of work: commit when the block succeeds, roll back on any exception,
    and always return the connection to the pool."""
    connection = connect()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def dict_cursor(connection: Any) -> Any:
    """Create a psycopg2 dictionary cursor without importing the driver at startup."""
    from psycopg2.extras import RealDictCursor

    return connection.cursor(cursor_factory=RealDictCursor)
