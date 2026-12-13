"""Fixture PostgreSQL thật cho test tích hợp backend.

Harness (scripts/test.sh, docker-compose.test.yml) đặt TEST_DATABASE_URL trỏ tới
database quản trị của container postgis và TEST_DATABASE_TEMPLATE là database đã
áp database/schema_19_tables.sql; fixture áp thêm database/migrations một lần mỗi phiên
(bảng schema_migrations). Mỗi test dùng fixture nhận một database sạch
clone từ template, xóa khi test kết thúc. Không có TEST_DATABASE_URL thì test bị bỏ qua.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest


@pytest.fixture(scope="session")
def _pg_admin_dsn() -> str:
    dsn = os.getenv("TEST_DATABASE_URL", "").strip()
    if not dsn:
        pytest.skip("Cần PostgreSQL thật: chạy qua scripts/test.sh hoặc scripts/test.ps1")
    return dsn


def _admin_execute(admin_dsn: str, statement: Any) -> None:
    import psycopg2

    connection = psycopg2.connect(admin_dsn)
    try:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute(statement)
    finally:
        connection.close()


@pytest.fixture(scope="session")
def _pg_template(_pg_admin_dsn: str) -> str:
    """Tên database mẫu, đã áp mọi file database/migrations (một lần mỗi phiên pytest)."""
    from psycopg2.extensions import make_dsn

    from backend.migrations import apply_migrations

    template = os.getenv("TEST_DATABASE_TEMPLATE", "ev_sharegrid_template")
    # Runner đóng kết nối khi xong: CREATE DATABASE ... TEMPLATE cần mẫu không còn ai nối.
    apply_migrations(make_dsn(_pg_admin_dsn, dbname=template))
    return template


@pytest.fixture
def pg_database_url(
    _pg_admin_dsn: str, _pg_template: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[str]:
    """DSN của một database sạch có đủ schema; backend.db.connect() cũng trỏ vào đây."""
    from psycopg2 import sql
    from psycopg2.extensions import make_dsn

    template = _pg_template
    name = f"evsg_test_{uuid.uuid4().hex[:12]}"
    _admin_execute(
        _pg_admin_dsn,
        sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
            sql.Identifier(name), sql.Identifier(template)
        ),
    )
    dsn = make_dsn(_pg_admin_dsn, dbname=name)
    monkeypatch.setenv("DATABASE_URL", dsn)
    try:
        yield dsn
    finally:
        _admin_execute(
            _pg_admin_dsn,
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)),
        )


@pytest.fixture
def db_conn(pg_database_url: str) -> Iterator[Any]:
    """Kết nối psycopg2 tới database sạch của test (không autocommit)."""
    import psycopg2

    connection = psycopg2.connect(pg_database_url)
    try:
        yield connection
    finally:
        connection.close()
