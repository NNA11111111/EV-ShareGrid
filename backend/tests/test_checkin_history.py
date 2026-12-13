"""Lịch sử check-in MÔ PHỎNG cho model dự báo (scripts/generate_checkin_history.py, EV-N08)."""

import shutil
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from psycopg2.extensions import parse_dsn
from psycopg2.extras import RealDictCursor

from backend import forecast_pipeline as fp
from scripts import generate_checkin_history as gch
from scripts import import_catalog

ROOT = Path(__file__).resolve().parents[2]
END = date(2026, 12, 11)


@pytest.fixture(scope="module")
def history():
    return gch.generate_history(END, days=56, seed=7, holidays={date(2026, 11, 2)})


def test_rejects_history_outside_56_to_90_days():
    with pytest.raises(ValueError):
        gch.generate_history(END, days=28)
    with pytest.raises(ValueError):
        gch.generate_history(END, days=91)


def test_day_types_match_forecast_engine():
    holidays = {date(2026, 9, 2)}
    assert gch.day_type(date(2026, 9, 2), holidays) == "HOLIDAY"
    assert gch.day_type(date(2026, 12, 12), holidays) == "WEEKEND"  # thứ Bảy
    assert gch.day_type(date(2026, 12, 11), holidays) == "WEEKDAY"
    assert gch.holidays_from_env("2026-09-01, 2026-09-02") == {date(2026, 9, 1), date(2026, 9, 2)}


def test_each_checked_in_request_has_one_simulated_session(history):
    sessions = defaultdict(list)
    for session in history.sessions:
        sessions[session["request_id"]].append(session)
    start = datetime.combine(END - timedelta(days=56), datetime.min.time(), gch.LOCAL_TZ)
    statuses = defaultdict(int)
    for request in history.requests:
        statuses[request["status"]] += 1
        assert start <= request["arrival_time"] < start + timedelta(days=56)
        assert 0 <= request["soc_now"] < request["soc_target"] <= 100
        own = sessions.get(request["request_id"], [])
        if request["status"] == "DONE":
            assert len(own) == 1
            session = own[0]
            late = session["start_time"] - request["arrival_time"]
            assert timedelta(0) <= late <= timedelta(minutes=30)
            assert session["start_time"] < session["end_time"] <= request["departure_time"]
            assert 0 < session["energy_kwh"] <= request["energy_needed_kwh"] + 1e-9
            assert session["is_simulated"] is True and session["status"] == "COMPLETED"
        else:
            assert request["status"] in {"NO_SHOW", "FAILED"} and not own
    no_show = statuses["NO_SHOW"] / len(history.requests)
    assert 0.04 <= no_show <= 0.11
    assert statuses["FAILED"] / len(history.requests) < 0.01
    assert history.config["data_label"] == "SIMULATED"
    assert history.config["holidays"] == ["2026-11-02"]


def test_no_port_or_vehicle_is_double_booked(history):
    by_port = defaultdict(list)
    for session in history.sessions:
        by_port[session["port_id"]].append((session["start_time"], session["end_time"]))
    for spans in by_port.values():
        spans.sort()
        assert all(prev[1] <= nxt[0] for prev, nxt in zip(spans, spans[1:]))
    by_vehicle = defaultdict(list)
    for request in history.requests:
        by_vehicle[request["vehicle_id"]].append((request["arrival_time"], request["departure_time"]))
    for spans in by_vehicle.values():
        spans.sort()
        assert all(prev[1] <= nxt[0] for prev, nxt in zip(spans, spans[1:]))


def test_weekends_get_more_evening_hotspot_share(history):
    share = {}
    for kind in ("WEEKDAY", "WEEKEND"):
        rows = [r for r in history.requests
                if gch.day_type(r["arrival_time"].date(), {date(2026, 11, 2)}) == kind]
        share[kind] = sum(r["behavior_profile"] == "HOTSPOT" for r in rows) / len(rows)
    assert share["WEEKEND"] > share["WEEKDAY"]


@pytest.fixture
def seeded_db(pg_database_url, tmp_path, monkeypatch):
    shutil.copy(ROOT / "data" / "grid_cluster.csv", tmp_path / "grid_cluster.csv")
    monkeypatch.setattr(import_catalog, "DATA_DIR", str(tmp_path))
    frames = import_catalog.clean_and_extract_catalogs()
    monkeypatch.setattr(import_catalog, "DB_CONFIG", parse_dsn(pg_database_url))
    import_catalog.seed_postgres_database(*frames)


def _scalar(db_conn, query, params=()):
    with db_conn.cursor() as cursor:
        cursor.execute(query, params)
        return cursor.fetchone()[0]


def test_load_history_feeds_forecast_pipeline_and_reruns_cleanly(seeded_db, db_conn, history):
    with db_conn, db_conn.cursor() as cursor:
        first = gch.load_history(cursor, history)
    with db_conn, db_conn.cursor() as cursor:
        second = gch.load_history(cursor, history)

    assert first["scenario_id"] == second["scenario_id"]
    assert _scalar(db_conn, "SELECT count(*) FROM charging_request WHERE scenario_id = %s",
                   (first["scenario_id"],)) == len(history.requests)
    assert _scalar(db_conn, "SELECT count(*) FROM charging_session s JOIN charging_request r USING (request_id) "
                            "WHERE r.scenario_id = %s AND s.is_simulated", (first["scenario_id"],)) == len(history.sessions)
    assert _scalar(db_conn, "SELECT source_type FROM simulation_scenario WHERE name = %s",
                   (gch.SCENARIO_NAME,)) == "SIMULATED"

    now = datetime.combine(END, datetime.min.time(), gch.LOCAL_TZ)
    expected = history.checkins_by_cluster_hour()
    with db_conn.cursor(cursor_factory=RealDictCursor) as cursor:
        simulated = fp.checkin_history(cursor, 1, now, include_simulated=True, hours=56 * 24)
        real_only = fp.checkin_history(cursor, 1, now, include_simulated=False, hours=56 * 24)
    assert real_only == []
    assert sum(item["arrivals"] for item in simulated) == sum(
        count for (cluster, _hour), count in expected.items() if cluster == 1)
    assert simulated[-1]["hour_start"] == now - timedelta(hours=1)



def test_history_loaded_tells_the_seed_step_to_skip_a_second_load(seeded_db, db_conn, history):
    with db_conn.cursor() as cursor:
        assert gch.history_loaded(cursor) is False
    with db_conn, db_conn.cursor() as cursor:
        gch.load_history(cursor, history)
    with db_conn.cursor() as cursor:
        assert gch.history_loaded(cursor) is True
    db_conn.commit()



def test_sessions_follow_ports_renumbered_on_an_old_volume(seeded_db, db_conn, history):
    with db_conn, db_conn.cursor() as cursor:
        cursor.execute("UPDATE port SET port_id = port_id + 5000000")
    with db_conn, db_conn.cursor() as cursor:
        loaded = gch.load_history(cursor, history)

    assert _scalar(db_conn, "SELECT count(*) FROM charging_session s JOIN charging_request r USING (request_id) "
                            "WHERE r.scenario_id = %s AND s.port_id >= 5000000",
                   (loaded["scenario_id"],)) == len(history.sessions)


def test_pipeline_cli_passes_history_window_and_fixed_now(monkeypatch, capsys):
    seen = {}

    def fake_training(cluster_id, **kwargs):
        seen.update(kwargs, cluster_id=cluster_id)
        return {"trained_hours": 2160, "best_model": "HOURLY_MEAN", "data_label": "SIMULATED",
                "results": [{"model": "HOURLY_MEAN", "metrics": {"mae": 1.0, "rmse": 2.0}}]}

    monkeypatch.setattr(fp, "run_training", fake_training)
    assert fp.main(["--cluster", "1", "--train", "--include-simulated", "--history-days", "90",
                    "--now", "2026-12-11T00:00:00"]) == 0
    assert seen["history_hours"] == 90 * 24
    assert seen["now"] == datetime(2026, 12, 11, tzinfo=fp.VN)
    assert seen["include_simulated"] is True
    assert "MAE 1.000" in capsys.readouterr().out
