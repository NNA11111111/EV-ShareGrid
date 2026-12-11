"""Test mẫu cho harness PostgreSQL thật (scripts/test.sh, fixture trong conftest.py)."""

import pytest

from backend.db import connect, dict_cursor


def test_backend_connect_reaches_postgis_with_full_schema(pg_database_url):
    with connect() as connection, dict_cursor(connection) as cursor:
        cursor.execute("SELECT postgis_version() AS version")
        assert cursor.fetchone()["version"]
        cursor.execute(
            "SELECT count(*) AS n FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' "
            "AND table_name NOT IN ('spatial_ref_sys', 'schema_migrations')"
        )
        assert cursor.fetchone()["n"] == 20  # 19 bảng nghiệp vụ + audit_log (D-09)
    connection.close()


def test_test_database_already_has_every_repo_migration(db_conn):
    from backend.migrations import MIGRATIONS_DIR

    with db_conn.cursor() as cursor:
        cursor.execute("SELECT filename FROM schema_migrations ORDER BY filename")
        recorded = [row[0] for row in cursor.fetchall()]
    assert recorded == sorted(path.name for path in MIGRATIONS_DIR.glob("*.sql"))


@pytest.mark.parametrize("attempt", [1, 2])
def test_each_test_gets_a_clean_database(db_conn, attempt):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO grid_cluster (name, province, grid_limit_kw) "
            "VALUES ('Hải Châu – Trung tâm', 'Đà Nẵng', 500)"
        )
        cursor.execute("SELECT count(*) FROM grid_cluster")
        assert cursor.fetchone()[0] == 1
    db_conn.commit()
