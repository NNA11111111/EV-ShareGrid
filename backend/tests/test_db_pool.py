"""Connection pool sau backend.db.connect() và helper unit-of-work (ticket 05, EV-T06c)."""

import pytest

from backend.db import close_pool, connect, transaction


@pytest.fixture
def pooled_db(pg_database_url, monkeypatch):
    monkeypatch.setenv("DB_POOL_MAXCONN", "2")
    close_pool()
    yield pg_database_url
    close_pool()


def _backend_pid(connection) -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return int(cursor.fetchone()[0])


def test_fifty_sequential_calls_reuse_at_most_maxconn_real_connections(pooled_db):
    pids = set()
    for _ in range(50):
        connection = connect()
        try:
            pids.add(_backend_pid(connection))
        finally:
            connection.close()

    assert 1 <= len(pids) <= 2


def _cluster_count() -> int:
    connection = connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM grid_cluster")
            return int(cursor.fetchone()[0])
    finally:
        connection.close()


def _insert_cluster(connection) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO grid_cluster (name, province, grid_limit_kw) "
            "VALUES ('Hải Châu – Trung tâm', 'Đà Nẵng', 500)"
        )


def test_error_inside_unit_of_work_rolls_back_and_returns_connection(pooled_db, monkeypatch):
    monkeypatch.setenv("DB_POOL_MAXCONN", "1")
    monkeypatch.setenv("DB_POOL_TIMEOUT_SECONDS", "0.5")

    with pytest.raises(RuntimeError, match="boom"):
        with transaction() as connection:
            _insert_cluster(connection)
            raise RuntimeError("boom")

    # Pool chỉ có 1 kết nối: lần mượn này sẽ hết thời gian chờ nếu khối lỗi làm rò kết nối.
    assert _cluster_count() == 0


def test_connection_dropped_without_close_goes_back_to_pool(pooled_db, monkeypatch):
    monkeypatch.setenv("DB_POOL_MAXCONN", "1")
    monkeypatch.setenv("DB_POOL_TIMEOUT_SECONDS", "0.5")

    def route_that_forgets_close():
        connection = connect()
        _backend_pid(connection)

    route_that_forgets_close()

    assert _cluster_count() == 0


def test_uncommitted_or_failed_work_is_discarded_when_connection_returns(pooled_db, monkeypatch):
    monkeypatch.setenv("DB_POOL_MAXCONN", "1")
    connection = connect()
    _insert_cluster(connection)
    with pytest.raises(Exception):
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM bang_khong_ton_tai")
    connection.close()

    assert _cluster_count() == 0


def test_unit_of_work_commits_when_block_succeeds(pooled_db):
    with transaction() as connection:
        _insert_cluster(connection)

    assert _cluster_count() == 1
