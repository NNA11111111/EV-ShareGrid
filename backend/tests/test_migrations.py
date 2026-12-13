"""Runner migration trên PostgreSQL thật (harness scripts/test.sh)."""

import psycopg2
import pytest

from backend.migrations import MIGRATIONS_DIR, apply_migrations


def _simulate_volume_before_runner(db_conn):
    """Volume cũ: tạo bằng initdb trước khi có cột password_hash và bảng schema_migrations."""
    with db_conn.cursor() as cursor:
        cursor.execute("DROP TABLE IF EXISTS schema_migrations")
        cursor.execute("ALTER TABLE app_user DROP COLUMN password_hash")
    db_conn.commit()


def _has_password_hash(db_conn):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'app_user' AND column_name = 'password_hash'"
        )
        return cursor.fetchone() is not None


def test_old_volume_receives_pending_migrations_without_reset(pg_database_url, db_conn):
    _simulate_volume_before_runner(db_conn)
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO app_user (role, full_name, email) VALUES ('USER', 'Khách cũ', 'old@sharegrid.vn')"
        )
    db_conn.commit()

    applied = apply_migrations(pg_database_url)

    assert applied == sorted(path.name for path in MIGRATIONS_DIR.glob("*.sql"))
    assert _has_password_hash(db_conn)
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM app_user WHERE email = 'old@sharegrid.vn'")
        assert cursor.fetchone()[0] == 1


def test_old_volume_vehicle_table_gets_archive_column_and_partial_plate_unique(
    pg_database_url, db_conn
):
    """Migration 050 (ticket 14): volume cũ có UNIQUE(plate_number), chưa có archived_at."""
    with db_conn.cursor() as cursor:
        cursor.execute("DROP TABLE IF EXISTS schema_migrations")
        cursor.execute("DROP INDEX uq_vehicle_plate_active")
        cursor.execute("ALTER TABLE vehicle DROP COLUMN archived_at")
        cursor.execute("ALTER TABLE vehicle ADD CONSTRAINT vehicle_plate_number_key UNIQUE (plate_number)")
        cursor.execute("INSERT INTO vehicle (plate_number) VALUES ('43A-123.45')")
    db_conn.commit()

    assert "050_vehicle_archive.sql" in apply_migrations(pg_database_url)

    with db_conn.cursor() as cursor:
        cursor.execute("UPDATE vehicle SET archived_at = now() WHERE plate_number = '43A-123.45'")
        cursor.execute("INSERT INTO vehicle (plate_number) VALUES ('43A-123.45')")
        with pytest.raises(psycopg2.errors.UniqueViolation):
            cursor.execute("INSERT INTO vehicle (plate_number) VALUES ('43A-123.45')")
    db_conn.rollback()


def test_second_run_changes_nothing(pg_database_url):
    apply_migrations(pg_database_url)

    assert apply_migrations(pg_database_url) == []


def test_failing_migration_rolls_back_whole_run(pg_database_url, db_conn, tmp_path):
    (tmp_path / "001_add_note.sql").write_text(
        "ALTER TABLE port ADD COLUMN maintenance_note TEXT;", encoding="utf-8"
    )
    (tmp_path / "002_broken.sql").write_text(
        "ALTER TABLE no_such_table ADD COLUMN x INT;", encoding="utf-8"
    )

    with pytest.raises(psycopg2.errors.UndefinedTable):
        apply_migrations(pg_database_url, tmp_path)

    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'port' AND column_name = 'maintenance_note'"
        )
        assert cursor.fetchone()[0] == 0
    (tmp_path / "002_broken.sql").write_text("SELECT 1;", encoding="utf-8")
    assert apply_migrations(pg_database_url, tmp_path) == ["001_add_note.sql", "002_broken.sql"]


def test_rejects_file_not_named_as_migration(pg_database_url, tmp_path):
    (tmp_path / "add_note.sql").write_text("SELECT 1;", encoding="utf-8")

    with pytest.raises(ValueError, match="NNN_"):
        apply_migrations(pg_database_url, tmp_path)


def test_power_slot_checks_keep_old_dirty_rows_but_block_new_ones(db_conn):
    with db_conn.cursor() as cursor:
        cursor.execute("ALTER TABLE schedule DROP CONSTRAINT chk_schedule_slot_aligned")
        cursor.execute("INSERT INTO schedule (slot_start, power_kw) VALUES ('2026-12-10T10:07:00+07:00', 1)")
        cursor.execute((MIGRATIONS_DIR / "371_power_slot_checks.sql").read_text(encoding="utf-8"))
        cursor.execute(
            "SELECT conname, convalidated FROM pg_constraint WHERE conname IN "
            "('chk_schedule_slot_aligned', 'chk_station_power_non_negative', 'chk_cluster_grid_limit_positive')"
        )
        assert dict(cursor.fetchall()) == {
            "chk_schedule_slot_aligned": False,
            "chk_station_power_non_negative": True,
            "chk_cluster_grid_limit_positive": True,
        }
        with pytest.raises(psycopg2.errors.CheckViolation):
            cursor.execute("INSERT INTO schedule (slot_start, power_kw) VALUES ('2026-12-10T10:08:00+07:00', 1)")
    db_conn.rollback()
