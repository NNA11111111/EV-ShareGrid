"""Áp migration SQL cho volume PostgreSQL đã tồn tại.

`docker-entrypoint-initdb.d` chỉ chạy `database/schema_19_tables.sql` khi volume còn trống,
nên thay đổi schema sau đó nằm trong `database/migrations/NNN_<mô tả>.sql`. Runner ghi các
file đã áp vào bảng `schema_migrations` và chỉ chạy file chưa có, theo thứ tự tên.

Quy ước cho file migration:
- Sửa đồng thời `schema_19_tables.sql` (DB mới) và thêm file migration (volume cũ). DB mới
  cũng chạy migration một lần, nên câu lệnh phải chịu được schema đã có thay đổi đó
  (`IF NOT EXISTS`, `DROP ... IF EXISTS`, kiểm tra trước khi thêm constraint).
- Không viết `BEGIN`/`COMMIT`: runner chạy cả lượt trong một transaction, khóa bằng advisory
  lock để seed và backend khởi động cùng lúc không áp trùng. Lỗi ở file nào thì cả lượt
  rollback, không ghi nhận gì.

Chạy tay: `python -m backend.migrations` (đọc DATABASE_URL hoặc POSTGRES_*).

`sync_id_sequences` dùng cho script seed nạp ID tường minh (scripts/import_catalog.py,
scripts/generate_100k_data.py) để INSERT sau đó không trùng khóa (23505).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "database" / "migrations"
_MIGRATION_NAME = re.compile(r"^\d{3}_[A-Za-z0-9_]+\.sql$")
# Khóa advisory cố định cho runner: hai tiến trình áp migration cùng lúc sẽ xếp hàng.
_ADVISORY_LOCK_KEY = 7_357_000_001


def _migration_files(migrations_dir: Path) -> list[Path]:
    files = sorted(path for path in migrations_dir.glob("*.sql") if path.is_file())
    invalid = [path.name for path in files if not _MIGRATION_NAME.match(path.name)]
    if invalid:
        raise ValueError(f"Tên migration phải dạng NNN_mo_ta.sql: {', '.join(invalid)}")
    return files


def _apply(connection: Any, migrations_dir: Path) -> list[str]:
    files = _migration_files(migrations_dir)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_ADVISORY_LOCK_KEY,))
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                filename TEXT PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        cursor.execute("SELECT filename FROM schema_migrations")
        done = {row[0] for row in cursor.fetchall()}
        applied = []
        for path in files:
            if path.name in done:
                continue
            cursor.execute(path.read_text(encoding="utf-8"))
            cursor.execute("INSERT INTO schema_migrations (filename) VALUES (%s)", (path.name,))
            applied.append(path.name)
    return applied


_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


def sync_id_sequences(cursor: Any, keys: dict[str, str]) -> None:
    """Đẩy sequence BIGSERIAL của từng bảng lên ít nhất max(id) sau khi nạp ID tường minh.

    `keys` ánh xạ bảng -> cột khóa. Không bao giờ lùi sequence (giữ nextval đã cấp cho
    transaction khác); khóa bảng tới hết transaction của người gọi để không ai chèn xen.
    """
    for table, column in keys.items():
        if not (_IDENTIFIER.match(table) and _IDENTIFIER.match(column)):
            raise ValueError(f"Tên bảng/cột không hợp lệ: {table}.{column}")
        cursor.execute(f"LOCK TABLE {table} IN SHARE ROW EXCLUSIVE MODE")
        cursor.execute(
            f"""
            SELECT setval(seq, GREATEST(max_id, last_value, 1),
                          COALESCE(max_id, last_value) IS NOT NULL)
            FROM (
                SELECT seq, (SELECT max({column}) FROM {table}) AS max_id,
                       pg_sequence_last_value(seq) AS last_value
                FROM (SELECT pg_get_serial_sequence(%s, %s)::regclass AS seq) AS s
            ) AS state
            """,
            (table, column),
        )


def apply_migrations(dsn: str | None = None, migrations_dir: Path | str | None = None) -> list[str]:
    """Áp các migration chưa chạy; trả về tên file vừa áp (rỗng nếu không có gì đổi)."""
    import psycopg2

    if dsn is None:
        from backend.db import connect

        connection = connect()
    else:
        connection = psycopg2.connect(dsn)
    try:
        with connection:
            return _apply(connection, Path(migrations_dir or MIGRATIONS_DIR))
    finally:
        connection.close()


def main() -> int:
    applied = apply_migrations()
    if applied:
        print(f"Đã áp {len(applied)} migration: {', '.join(applied)}")
    else:
        print("Schema đã cập nhật, không có migration mới.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
