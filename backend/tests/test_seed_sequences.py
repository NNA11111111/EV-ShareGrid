"""Seed nạp ID tường minh vẫn để sequence đi trước: INSERT mới không lỗi 23505.

Chạy seed thật (scripts/import_catalog.py, scripts/generate_100k_data.py) trên PostgreSQL
của harness.
"""

import shutil
from pathlib import Path

import pytest
from psycopg2.extensions import parse_dsn

from scripts import generate_100k_data, import_catalog

ROOT = Path(__file__).resolve().parents[2]

# Bảng seed nạp ID tường minh -> cột khóa.
CATALOG_KEYS = {
    "app_user": "user_id",
    "grid_cluster": "cluster_id",
    "vehicle_model": "model_id",
    "vehicle": "vehicle_id",
    "charging_station": "station_id",
    "port": "port_id",
    "tariff_window": "tariff_id",
}


@pytest.fixture
def seed_db_config(pg_database_url, monkeypatch):
    config = parse_dsn(pg_database_url)
    monkeypatch.setattr(import_catalog, "DB_CONFIG", config)
    monkeypatch.setattr(generate_100k_data, "DB_CONFIG", config)
    return config


@pytest.fixture(scope="module")
def catalog_frames(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("catalog")
    shutil.copy(ROOT / "data" / "grid_cluster.csv", data_dir / "grid_cluster.csv")
    patch = pytest.MonkeyPatch()
    patch.setattr(import_catalog, "DATA_DIR", str(data_dir))
    try:
        yield data_dir, import_catalog.clean_and_extract_catalogs()
    finally:
        patch.undo()


def _seed_catalog(catalog_frames, monkeypatch):
    data_dir, frames = catalog_frames
    monkeypatch.setattr(import_catalog, "DATA_DIR", str(data_dir))
    import_catalog.seed_postgres_database(*frames)


def _sequence_gaps(db_conn, keys):
    """Bảng có max(id) vượt giá trị sequence sẽ cấp tiếp (nextval tiếp theo <= max)."""
    gaps = {}
    with db_conn.cursor() as cursor:
        for table, column in keys.items():
            cursor.execute(
                f"SELECT max({column}), pg_sequence_last_value(pg_get_serial_sequence(%s, %s)) "
                f"FROM {table}",
                (table, column),
            )
            max_id, last_value = cursor.fetchone()
            if max_id is not None and (last_value or 0) < max_id:
                gaps[table] = (max_id, last_value)
    return gaps


def test_catalog_seed_leaves_every_sequence_ahead_of_seeded_ids(
    seed_db_config, catalog_frames, monkeypatch, db_conn
):
    _seed_catalog(catalog_frames, monkeypatch)

    assert _sequence_gaps(db_conn, CATALOG_KEYS) == {}


def test_rows_created_after_catalog_seed_get_fresh_ids(
    seed_db_config, catalog_frames, monkeypatch, db_conn
):
    _seed_catalog(catalog_frames, monkeypatch)

    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO app_user (role, full_name, email) "
            "VALUES ('HOST', 'Chủ trạm mới', 'host-moi@sharegrid.vn') RETURNING user_id"
        )
        user_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO grid_cluster (name, province, grid_limit_kw) "
            "VALUES ('Cụm mới', 'Đà Nẵng', 200) RETURNING cluster_id"
        )
        cluster_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO vehicle_model (brand, model_name, battery_kwh, max_kw) "
            "VALUES ('VinFast', 'Mẫu thử', 40, 50) RETURNING model_id"
        )
        model_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO vehicle (user_id, model_id, plate_number) "
            "VALUES (%s, %s, '43A-999.99')",
            (user_id, model_id),
        )
        cursor.execute(
            "INSERT INTO charging_station (cluster_id, owner_id, name, address, province, "
            "station_power_kw) VALUES (%s, %s, 'Trạm mới', '1 Bạch Đằng', 'Đà Nẵng', 22) "
            "RETURNING station_id",
            (cluster_id, user_id),
        )
        station_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO port (station_id, port_code, connector_type, max_power_kw) "
            "VALUES (%s, 'P1', 'Type2', 11)",
            (station_id,),
        )
        cursor.execute(
            "INSERT INTO tariff_window (cluster_id, day_type, band, start_time, end_time, "
            "price_vnd_kwh) VALUES (%s, 'WEEKDAY', 'NORMAL', '00:00', '24:00', 2700)",
            (cluster_id,),
        )
    db_conn.commit()


def test_catalog_seed_twice_keeps_sequences_ahead(
    seed_db_config, catalog_frames, monkeypatch, db_conn
):
    _seed_catalog(catalog_frames, monkeypatch)
    _seed_catalog(catalog_frames, monkeypatch)

    assert _sequence_gaps(db_conn, CATALOG_KEYS) == {}


def test_catalog_seed_never_rewinds_a_sequence_already_ahead(
    seed_db_config, catalog_frames, monkeypatch, db_conn
):
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT setval(pg_get_serial_sequence('port', 'port_id'), 5000)")
    db_conn.commit()

    _seed_catalog(catalog_frames, monkeypatch)

    with db_conn.cursor() as cursor:
        cursor.execute("SELECT pg_sequence_last_value(pg_get_serial_sequence('port', 'port_id'))")
        # Seed demo (SIMULATED) lấy ID mới từ sequence nên giá trị có thể tăng, không được lùi.
        assert cursor.fetchone()[0] >= 5000


def test_scenario_seed_leaves_sequence_ahead(seed_db_config, db_conn):
    generate_100k_data.seed_simulation_scenarios()

    assert _sequence_gaps(db_conn, {"simulation_scenario": "scenario_id"}) == {}
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO simulation_scenario (name, active_requests) VALUES ('Mới', 50)"
        )
    db_conn.commit()


def test_migration_moves_a_sequence_left_behind_by_an_old_seed(pg_database_url, db_conn):
    from backend.migrations import MIGRATIONS_DIR, apply_migrations

    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO simulation_scenario (scenario_id, name, active_requests) "
            "VALUES (1, 'A', 100), (2, 'B', 500), (6, 'C', 10000)"
        )
        cursor.execute("SELECT setval(pg_get_serial_sequence('simulation_scenario', 'scenario_id'), 4)")
        cursor.execute("SELECT setval(pg_get_serial_sequence('port', 'port_id'), 5000)")
        cursor.execute("DELETE FROM schema_migrations WHERE filename = '350_sync_seed_sequences.sql'")
    db_conn.commit()

    assert "350_sync_seed_sequences.sql" in apply_migrations(pg_database_url, MIGRATIONS_DIR)

    assert _sequence_gaps(db_conn, {"simulation_scenario": "scenario_id"}) == {}
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO simulation_scenario (name, active_requests) VALUES ('Mới', 50) RETURNING scenario_id"
        )
        assert cursor.fetchone()[0] == 7
        cursor.execute("SELECT pg_sequence_last_value(pg_get_serial_sequence('port', 'port_id'))")
        assert cursor.fetchone()[0] == 5000
    db_conn.commit()


def test_scenario_seed_keeps_forecast_history_scenario_and_is_idempotent(seed_db_config, db_conn):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO simulation_scenario (name, source_type, active_requests) "
            "VALUES ('FORECAST_HISTORY_SIM', 'SIMULATED', 22286) RETURNING scenario_id"
        )
        history_id = cursor.fetchone()[0]
    db_conn.commit()

    generate_100k_data.seed_simulation_scenarios()
    generate_100k_data.seed_simulation_scenarios()

    with db_conn.cursor() as cursor:
        cursor.execute("SELECT name, active_requests FROM simulation_scenario WHERE scenario_id = %s", (history_id,))
        assert cursor.fetchone() == ("FORECAST_HISTORY_SIM", 22286)
        cursor.execute(
            "SELECT active_requests, COUNT(*) FROM simulation_scenario "
            "WHERE name LIKE 'Kịch bản Thực nghiệm %%' GROUP BY active_requests ORDER BY active_requests"
        )
        assert cursor.fetchall() == [(size, 1) for size in generate_100k_data.SCENARIOS]
    assert _sequence_gaps(db_conn, {"simulation_scenario": "scenario_id"}) == {}


def test_registered_file_scenarios_are_runnable(seed_db_config, db_conn):
    from backend.routes import admin_benchmark
    from scripts.register_benchmark_scenarios import register_benchmark_scenarios, scenario_sizes

    sizes = scenario_sizes()
    assert sizes == generate_100k_data.SCENARIOS
    with db_conn.cursor() as cursor:
        registered = register_benchmark_scenarios(cursor, sizes)
    db_conn.commit()

    assert sorted(registered) == sizes
    for size in sizes:
        assert admin_benchmark._scenario_kind({}, size) == (True, "SCENARIO_FILE")
