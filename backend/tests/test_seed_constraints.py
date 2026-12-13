"""Seed demo SIMULATED, index nóng và CHECK trên PostgreSQL thật (ticket 12: EV-T09, NEW-T20).

Seed chạy bằng script thật (scripts/import_catalog.py) trên database sạch của harness.
"""

import csv
import math
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2
import pytest
from fastapi.testclient import TestClient
from psycopg2 import errors
from psycopg2.extensions import parse_dsn
from psycopg2.extras import execute_values

from backend import ai_contract, worker
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from scripts import import_catalog

TZ = ZoneInfo("Asia/Ho_Chi_Minh")

ROOT = Path(__file__).resolve().parents[2]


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


@pytest.fixture
def seeded_db(pg_database_url, catalog_frames, monkeypatch, db_conn):
    """Database sạch đã chạy seed catalog (khảo sát + demo) đúng như compose catalog-seed."""
    data_dir, frames = catalog_frames
    monkeypatch.setattr(import_catalog, "DB_CONFIG", parse_dsn(pg_database_url))
    monkeypatch.setattr(import_catalog, "DATA_DIR", str(data_dir))
    import_catalog.seed_postgres_database(*frames)
    return frames


def _rows(db_conn, query, params=()):
    with db_conn.cursor() as cursor:
        cursor.execute(query, params)
        columns = [column.name for column in cursor.description]
        rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
    db_conn.rollback()  # không giữ transaction đọc mở khi seed chạy tiếp
    return rows


def _demo_stations(db_conn):
    return _rows(
        db_conn,
        """
        SELECT s.station_id, s.cluster_id, s.status, s.verified, s.is_24h,
               s.open_time::text AS open_time, s.close_time::text AS close_time,
               s.supported_vehicle_type, s.source_ref, s.owner_id, u.role AS owner_role
        FROM charging_station s
        JOIN app_user u ON u.user_id = s.owner_id
        WHERE s.source_type = 'SIMULATED'
        ORDER BY s.station_id
        """,
    )


def test_demo_seed_adds_simulated_stations_for_each_demo_need(seeded_db, db_conn):
    stations = _demo_stations(db_conn)
    assert stations, "seed phải có trạm demo gắn nhãn SIMULATED"
    assert all(s["source_ref"] for s in stations)
    assert all(s["owner_role"] == "HOST" for s in stations)

    office_hours = [
        s for s in stations
        if not s["is_24h"] and (s["open_time"], s["close_time"]) == ("06:00:00", "22:00:00")
    ]
    assert len(office_hours) >= 2

    active = [s for s in stations if s["status"] == "ACTIVE"]
    assert all(s["verified"] for s in active)
    assert {3, 4} <= {s["cluster_id"] for s in active}

    motorbike_ports = _rows(
        db_conn,
        """
        SELECT p.port_id
        FROM port p
        JOIN charging_station s ON s.station_id = p.station_id
        WHERE s.source_type = 'SIMULATED' AND s.status = 'ACTIVE'
          AND s.supported_vehicle_type IN ('MOTORBIKE', 'ALL')
          AND p.connector_type = 'AC_HOME' AND p.status = 'ACTIVE'
        """,
    )
    assert motorbike_ports


def test_active_stations_belong_to_several_hosts(seeded_db, db_conn):
    owners = _rows(
        db_conn,
        """
        SELECT DISTINCT s.owner_id
        FROM charging_station s
        JOIN app_user u ON u.user_id = s.owner_id AND u.role = 'HOST'
        WHERE s.status = 'ACTIVE'
        """,
    )
    assert len(owners) >= 2


def test_demo_seed_leaves_survey_rows_as_surveyed(seeded_db, db_conn):
    _, stations, _, _ = seeded_db
    expected = {
        int(row.station_id): (row.status, bool(row.verified))
        for row in stations.itertuples()
        if row.source_type != "SIMULATED"  # bãi mẫu DEMO_SEED trong CSV (EV-A02)
    }
    survey = _rows(
        db_conn,
        "SELECT station_id, status, verified FROM charging_station "
        "WHERE source_type <> 'SIMULATED'",
    )
    assert {r["station_id"]: (r["status"], r["verified"]) for r in survey} == expected


def test_demo_seed_twice_adds_nothing(seeded_db, catalog_frames, db_conn):
    first = _demo_stations(db_conn)
    port_count = _rows(db_conn, "SELECT count(*) AS n FROM port")[0]["n"]

    import_catalog.seed_postgres_database(*catalog_frames[1])

    assert _demo_stations(db_conn) == first
    assert _rows(db_conn, "SELECT count(*) AS n FROM port")[0]["n"] == port_count


class _StubAI:
    """AI Engine giả: xếp mỗi request mới lên cổng ACTIVE đúng đầu nối mà xe bật được.

    Cổng ON_OFF phải cấp đúng công suất định mức, nên chỉ hợp lệ khi định mức <= công suất xe
    (giống ràng buộc của solver thật). Không có cổng như vậy thì request bị shortfall toàn phần.
    """

    def __init__(self):
        self.snapshots = []

    def post(self, url, *, json, timeout):
        self.snapshots.append(json)
        ports = {
            station["station_id"]: station["ports"] for station in json["stations"]
        }
        results, schedules = [], []
        for request in json["requests"]:
            usable = [
                port for port in ports.get(request["station_id"], [])
                if port["status"] == "ACTIVE"
                and port["connector_type"] == request["connector_type"]
                and port["min_power_kw"] <= request["vehicle_max_kw"]
            ]
            need = request["energy_needed_kwh"] - request["energy_delivered_kwh"]
            allocated = 0.0
            if usable:
                port = usable[0]
                power = min(port["max_power_kw"], request["vehicle_max_kw"])
                slot = datetime.fromisoformat(request["arrival_time"])
                slot = slot.replace(minute=slot.minute - slot.minute % 15, second=0)
                for _ in range(math.ceil(need / (power * 0.25))):
                    schedules.append({
                        "request_id": request["request_id"],
                        "port_id": port["port_id"],
                        "slot_start": slot.isoformat(timespec="seconds"),
                        "power_kw": power,
                    })
                    slot += timedelta(minutes=15)
                allocated = need
            results.append({
                "request_id": request["request_id"],
                "allocated_kwh": allocated,
                "shortfall_kwh": need - allocated,
                "expected_soc": 80.0 if allocated else 20.0,
                "estimated_cost_vnd": 0,
                "explanation": "Lịch giả lập trong test.",
            })
        body = {
            "status": "FEASIBLE",
            "algorithm": "LLF",
            "solve_ms": 1.0,
            "kpi": {
                "total_shortfall_kwh": sum(r["shortfall_kwh"] for r in results),
                "total_cost_vnd": 0,
                "peak_power_kw": 0,
                "on_time_rate": 1,
                "fairness": 1,
                "cap_violations": 0,
            },
            "request_results": results,
            "schedules": schedules,
        }

        class Response:
            status_code = 200
            text = ""

            @staticmethod
            def json():
                return body

        return Response()


@pytest.fixture
def client(seeded_db, monkeypatch):
    close_pool()
    monkeypatch.setenv("AI_URL", "http://ai-engine.test")
    stub = _StubAI()
    monkeypatch.setattr(ai_contract.httpx, "post", stub.post)
    yield TestClient(app), stub
    close_pool()


def test_motorbike_books_and_is_scheduled_on_demo_ac_home_station(client, db_conn, monkeypatch):
    http, stub = client
    user = _rows(
        db_conn,
        """
        SELECT u.user_id, u.email, u.full_name, v.vehicle_id
        FROM app_user u
        JOIN vehicle v ON v.user_id = u.user_id
        JOIN vehicle_model vm ON vm.model_id = v.model_id
        WHERE u.role = 'USER' AND vm.vehicle_type = 'MOTORBIKE' AND vm.connector_type = 'AC_HOME'
        ORDER BY v.vehicle_id LIMIT 1
        """,
    )
    assert user, "seed demo phải có USER sở hữu xe máy AC_HOME"
    user = user[0]
    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        lambda: AuthUser(user["user_id"], "USER", user["email"], user["full_name"]),
    )
    stations = http.get("/api/v1/stations", params={"status": "ACTIVE"}).json()["data"]
    motorbike_station = next(s for s in stations if s["supported_vehicle_type"] == "MOTORBIKE")
    detail = http.get(f"/api/v1/stations/{motorbike_station['station_id']}").json()["data"]
    ac_home_ports = {p["port_id"] for p in detail["ports"] if p["connector_type"] == "AC_HOME"}

    # Bãi xe máy mở 06:00–22:00: chọn khung 4 giờ nằm trọn trong giờ mở cửa bất kể lúc chạy test.
    now = datetime.now(TZ)
    arrival = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    if not 6 <= arrival.hour <= 18:
        arrival = arrival.replace(hour=7)
        if arrival <= now:
            arrival += timedelta(days=1)
    response = http.post("/api/v1/requests", json={
        "user_id": user["user_id"],
        "vehicle_id": user["vehicle_id"],
        "station_id": motorbike_station["station_id"],
        "arrival_time": arrival.isoformat(),
        "departure_time": (arrival + timedelta(hours=4)).isoformat(),
        "soc_now": 20,
        "soc_target": 80,
        "idempotency_key": "seed-motorbike-ac-home",
    })

    assert response.status_code == 202, response.text
    body = response.json()
    worker.run_until_idle("test-worker")
    assert http.get(f"/api/v1/jobs/{body['job_id']}").json()["status"] == "COMPLETED"
    schedule = http.get(f"/api/v1/requests/{body['request_id']}/schedule").json()
    assert schedule["shortfall_kwh"] == 0
    slots = schedule["slots"]
    assert slots
    assert {slot["port_id"] for slot in slots} <= ac_home_ports


# --- CHECK / UNIQUE (NEW-T20) ---------------------------------------------------------------


@pytest.fixture
def catalog_ids(db_conn):
    """Cụm + HOST + USER + mẫu xe + trạm tối thiểu để thử ràng buộc trên database sạch."""
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO grid_cluster (name, province, grid_limit_kw) "
            "VALUES ('Hải Châu – Trung tâm', 'Đà Nẵng', 500) RETURNING cluster_id"
        )
        cluster_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO app_user (role, full_name, email) "
            "VALUES ('HOST', 'Chủ trạm', 'host@test.vn') RETURNING user_id"
        )
        host_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO app_user (role, full_name, email) "
            "VALUES ('USER', 'Khách', 'user@test.vn') RETURNING user_id"
        )
        user_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO vehicle_model (brand, model_name, vehicle_type, connector_type, "
            "battery_kwh, max_kw) VALUES ('VinFast', 'VF 5 Plus', 'CAR', 'CCS2', 37.23, 50) "
            "RETURNING model_id"
        )
        model_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO charging_station (cluster_id, owner_id, name, address, province, "
            "station_power_kw) VALUES (%s, %s, 'Trạm thử', '1 Bạch Đằng', 'Đà Nẵng', 22) "
            "RETURNING station_id",
            (cluster_id, host_id),
        )
        station_id = cursor.fetchone()[0]
    db_conn.commit()
    return {"station_id": station_id, "user_id": user_id, "model_id": model_id}


def _db_error(db_conn, query, params=()):
    """Chạy câu lệnh; trả lớp lỗi psycopg2 nếu DB từ chối, None nếu DB nhận."""
    try:
        with db_conn.cursor() as cursor:
            cursor.execute(query, params)
        db_conn.commit()
        return None
    except psycopg2.Error as exc:
        db_conn.rollback()
        return type(exc)


def test_port_with_unknown_connector_is_rejected(catalog_ids, db_conn):
    assert _db_error(
        db_conn,
        "INSERT INTO port (station_id, port_code, connector_type, max_power_kw) "
        "VALUES (%s, 'P1', 'CCS2_DC', 60)",
        (catalog_ids["station_id"],),
    ) is errors.CheckViolation


def test_port_with_min_power_above_max_is_rejected(catalog_ids, db_conn):
    assert _db_error(
        db_conn,
        "INSERT INTO port (station_id, port_code, connector_type, min_power_kw, max_power_kw) "
        "VALUES (%s, 'P1', 'Type2', 12, 11)",
        (catalog_ids["station_id"],),
    ) is errors.CheckViolation


def test_valid_port_is_accepted(catalog_ids, db_conn):
    assert _db_error(
        db_conn,
        "INSERT INTO port (station_id, port_code, connector_type, min_power_kw, max_power_kw) "
        "VALUES (%s, 'P1', 'AC_HOME', 1, 1)",
        (catalog_ids["station_id"],),
    ) is None


@pytest.mark.parametrize("power_kw", [0, -1])
def test_schedule_slot_without_positive_power_is_rejected(db_conn, power_kw):
    assert _db_error(
        db_conn,
        "INSERT INTO schedule (slot_start, power_kw) VALUES ('2026-12-10T10:00:00+07:00', %s)",
        (power_kw,),
    ) is errors.CheckViolation


@pytest.mark.parametrize(
    ("slot_start", "expected"),
    [
        ("2026-12-10T10:15:00+07:00", None),
        ("2026-12-10T10:45:00+07:00", None),
        ("2026-12-10T10:07:00+07:00", errors.CheckViolation),
        ("2026-12-10T10:15:30+07:00", errors.CheckViolation),
        ("2026-12-10T10:15:00.5+07:00", errors.CheckViolation),
    ],
)
def test_schedule_slot_must_start_on_a_15_minute_boundary(db_conn, slot_start, expected):
    assert _db_error(
        db_conn,
        "INSERT INTO schedule (slot_start, power_kw) VALUES (%s, 1)",
        (slot_start,),
    ) is expected


@pytest.mark.parametrize(("power_kw", "expected"), [(0, None), (22, None), (-1, errors.CheckViolation)])
def test_station_power_cap_cannot_be_negative(catalog_ids, db_conn, power_kw, expected):
    assert _db_error(
        db_conn,
        "UPDATE charging_station SET station_power_kw = %s WHERE station_id = %s",
        (power_kw, catalog_ids["station_id"]),
    ) is expected


@pytest.mark.parametrize(("limit_kw", "expected"), [(0.5, None), (0, errors.CheckViolation), (-3, errors.CheckViolation)])
def test_cluster_grid_limit_must_be_positive(db_conn, limit_kw, expected):
    assert _db_error(
        db_conn,
        "INSERT INTO grid_cluster (name, province, grid_limit_kw) VALUES ('Cụm thử', 'Đà Nẵng', %s)",
        (limit_kw,),
    ) is expected


def test_power_and_slot_checks_are_validated_on_the_migrated_template(db_conn):
    names = ("chk_station_power_non_negative", "chk_cluster_grid_limit_positive", "chk_schedule_slot_aligned")
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT conname, convalidated FROM pg_constraint WHERE conname = ANY(%s)",
            (list(names),),
        )
        rows = dict(cursor.fetchall())
    assert rows == {name: True for name in names}


def test_second_default_vehicle_for_same_user_is_rejected(catalog_ids, db_conn):
    insert = (
        "INSERT INTO vehicle (user_id, model_id, plate_number, is_default) VALUES (%s, %s, %s, %s)"
    )
    user_id, model_id = catalog_ids["user_id"], catalog_ids["model_id"]
    assert _db_error(db_conn, insert, (user_id, model_id, "43A-000.01", True)) is None
    assert _db_error(db_conn, insert, (user_id, model_id, "43A-000.02", False)) is None

    assert _db_error(
        db_conn, insert, (user_id, model_id, "43A-000.03", True)
    ) is errors.UniqueViolation


def test_old_volume_data_is_normalized_before_constraints_apply(
    catalog_ids, pg_database_url, db_conn
):
    from backend.migrations import apply_migrations

    user_id, model_id = catalog_ids["user_id"], catalog_ids["model_id"]
    with db_conn.cursor() as cursor:
        # Volume cũ: chưa có ràng buộc của ticket 12, dữ liệu có alias đầu nối và hai xe mặc định.
        cursor.execute("ALTER TABLE port DROP CONSTRAINT chk_port_connector_type")
        cursor.execute("DROP INDEX uq_vehicle_default_per_user")
        cursor.execute(
            "DELETE FROM schema_migrations WHERE filename IN "
            "('040_port_schedule_checks.sql', '051_vehicle_one_default.sql')"
        )
        cursor.execute(
            "INSERT INTO port (station_id, port_code, connector_type, max_power_kw) "
            "VALUES (%s, 'P1', 'CCS2_DC', 60)",
            (catalog_ids["station_id"],),
        )
        cursor.execute(
            "INSERT INTO vehicle (user_id, model_id, plate_number, is_default) "
            "VALUES (%s, %s, '43A-000.01', TRUE), (%s, %s, '43A-000.02', TRUE) "
            "RETURNING vehicle_id",
            (user_id, model_id, user_id, model_id),
        )
        first_vehicle = min(row[0] for row in cursor.fetchall())
    db_conn.commit()

    applied = apply_migrations(pg_database_url)

    assert applied == ["040_port_schedule_checks.sql", "051_vehicle_one_default.sql"]
    port = _rows(db_conn, "SELECT connector_type FROM port")
    assert port == [{"connector_type": "CCS2"}]
    defaults = _rows(
        db_conn, "SELECT vehicle_id FROM vehicle WHERE user_id = %s AND is_default", (user_id,)
    )
    assert defaults == [{"vehicle_id": first_vehicle}]


def test_archived_default_vehicle_does_not_block_a_new_default(catalog_ids, db_conn):
    user_id, model_id = catalog_ids["user_id"], catalog_ids["model_id"]
    assert _db_error(
        db_conn,
        "INSERT INTO vehicle (user_id, model_id, plate_number, is_default, archived_at) "
        "VALUES (%s, %s, '43A-000.01', TRUE, now())",
        (user_id, model_id),
    ) is None

    assert _db_error(
        db_conn,
        "INSERT INTO vehicle (user_id, model_id, plate_number, is_default) "
        "VALUES (%s, %s, '43A-000.02', TRUE)",
        (user_id, model_id),
    ) is None


# --- Index nóng (EV-T09) --------------------------------------------------------------------

HOT_INDEXES = {
    "charging_request": {
        "idx_charging_request_cluster_status",
        "idx_charging_request_vehicle_arrival",
        "idx_charging_request_user",
    },
    "schedule": {"idx_schedule_request_slot", "idx_schedule_run"},
    "run_request": {"idx_run_request_request"},
    "charging_station": {"idx_charging_station_cluster_status"},
    "charging_session": {"idx_charging_session_request"},
    "notification": {"idx_notification_user_created"},
}


def test_hot_indexes_exist(db_conn):
    rows = _rows(db_conn, "SELECT tablename, indexname FROM pg_indexes WHERE schemaname = 'public'")
    present = {(r["tablename"], r["indexname"]) for r in rows}

    expected = {(table, index) for table, names in HOT_INDEXES.items() for index in names}
    assert expected - present == set()


def _load_scenario_10000(db_conn):
    """Nạp data/scenario_10000_requests.csv vào charging_request + lịch/kết quả một run.

    user/vehicle của file là 100k tài khoản giả lập không có trong seed catalog, nên mọi dòng
    gắn với USER/xe demo; cụm, trạm, giờ, trạng thái giữ nguyên theo file.
    """
    with open(ROOT / "data" / "scenario_10000_requests.csv", encoding="utf-8") as handle:
        scenario = list(csv.DictReader(handle))
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT user_id, vehicle_id FROM vehicle ORDER BY vehicle_id LIMIT 1")
        user_id, vehicle_id = cursor.fetchone()
        cursor.execute(
            "INSERT INTO simulation_scenario (name, active_requests) "
            "VALUES ('Kịch bản 10000 requests', 10000) RETURNING scenario_id"
        )
        scenario_id = cursor.fetchone()[0]
        execute_values(
            cursor,
            """
            INSERT INTO charging_request (
                user_id, vehicle_id, cluster_id, station_id, scenario_id, arrival_time,
                departure_time, soc_now, soc_target, battery_kwh_snapshot, max_kw_snapshot,
                energy_needed_kwh, status
            ) VALUES %s
            """,
            [
                (
                    user_id, vehicle_id, int(r["cluster_id"]), int(r["station_id"]), scenario_id,
                    r["arrival_time"], r["departure_time"], r["soc_now"], r["soc_target"],
                    r["battery_kwh_snapshot"], r["max_kw_snapshot"], r["energy_needed_kwh"],
                    r["status"],
                )
                for r in scenario
            ],
            page_size=1000,
        )
        cursor.execute(
            "INSERT INTO optimization_run (algorithm, status, solve_ms, n_requests) "
            "VALUES ('LLF', 'FEASIBLE', 1, 10000) RETURNING run_id"
        )
        run_id = cursor.fetchone()[0]
        cursor.execute(
            """
            INSERT INTO run_request (run_id, request_id, allocated_kwh, expected_soc, estimated_cost_vnd)
            SELECT %s, request_id, energy_needed_kwh, soc_target, 0 FROM charging_request
            """,
            (run_id,),
        )
        cursor.execute(
            """
            INSERT INTO schedule (run_id, request_id, slot_start, power_kw)
            SELECT %s, cr.request_id, cr.arrival_time + slot * INTERVAL '15 minutes', 7
            FROM charging_request cr CROSS JOIN generate_series(0, 3) AS slot
            """,
            (run_id,),
        )
        cursor.execute("SELECT max(request_id) FROM charging_request")
        request_id = cursor.fetchone()[0]
    db_conn.commit()
    with db_conn.cursor() as cursor:
        cursor.execute("ANALYZE charging_request, run_request, schedule")
    db_conn.commit()
    return request_id


def _plan_indexes(db_conn, query, params):
    """Tên các index xuất hiện trong kế hoạch EXPLAIN của câu truy vấn."""
    with db_conn.cursor() as cursor:
        cursor.execute("EXPLAIN (FORMAT JSON) " + query, params)
        plan = cursor.fetchone()[0]
    db_conn.rollback()
    found, stack = set(), [plan[0]["Plan"]]
    while stack:
        node = stack.pop()
        if "Index Name" in node:
            found.add(node["Index Name"])
        stack.extend(node.get("Plans", []))
    return found


def test_scenario_10000_queries_use_hot_indexes(seeded_db, db_conn):
    request_id = _load_scenario_10000(db_conn)

    # GET /requests/{id}/schedule: lịch đang hiệu lực + kết quả run của một request.
    assert "idx_schedule_request_slot" in _plan_indexes(
        db_conn,
        "SELECT * FROM schedule WHERE request_id = %s AND is_active ORDER BY slot_start",
        (request_id,),
    )
    assert "idx_run_request_request" in _plan_indexes(
        db_conn, "SELECT * FROM run_request WHERE request_id = %s", (request_id,)
    )
    # Pool của cụm theo trạng thái (sweeper / giám sát): request đã xếp hoặc đang sạc.
    assert "idx_charging_request_cluster_status" in _plan_indexes(
        db_conn,
        "SELECT request_id FROM charging_request "
        "WHERE cluster_id = %s AND status IN ('SCHEDULED', 'CONFIRMED', 'CHARGING')",
        (2,),
    )
