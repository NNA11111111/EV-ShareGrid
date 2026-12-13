from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from backend import sessions
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.tests.test_host_report import add_host, add_port, add_session
from backend.tests.test_tariff_book import (
    add_cluster, add_request, add_slots, add_station_with_port, add_tariffs,
)


TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CLIENT = TestClient(app)
RELEASED = ("CANCELLED", "NO_SHOW", "FAILED")


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


def at(hour, minute=0):
    return datetime(2026, 11, 20, hour, minute, tzinfo=TZ)


def as_user(user):
    app.dependency_overrides[get_current_user] = lambda: user


def add_plan(cursor, cluster_id, request_id, *, expected_soc=80, explanation="Đủ nhu cầu trước giờ rời."):
    cursor.execute(
        "INSERT INTO optimization_run (cluster_id, algorithm, status, solve_ms, n_requests) "
        "VALUES (%s, 'MILP_MPC', 'OPTIMAL', 12, 1) RETURNING run_id",
        (cluster_id,),
    )
    cursor.execute(
        "INSERT INTO run_request (run_id, request_id, allocated_kwh, shortfall_kwh, expected_soc, "
        "estimated_cost_vnd, explanation) VALUES (%s, %s, 10, 0, %s, 16200, %s)",
        (cursor.fetchone()[0], request_id, expected_soc, explanation),
    )


@pytest.fixture
def station(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        host = add_host(cursor, "host-status@sharegrid.vn")
        station_id, p1 = add_station_with_port(cursor, cluster_id)
        cursor.execute("UPDATE charging_station SET owner_id = %s WHERE station_id = %s",
                       (host.user_id, station_id))
        p2 = add_port(cursor, station_id, "P2")

        requests = {}
        user_id, rid = add_request(cursor, cluster_id, station_id, arrival=at(1, 0),
                                   departure=at(6), energy_kwh=7)
        add_slots(cursor, rid, p1, at(1), 4)
        requests["SCHEDULED"] = (user_id, rid)

        for index, status in enumerate(RELEASED):
            user_id, rid = add_request(cursor, cluster_id, station_id, arrival=at(1, index + 1),
                                       departure=at(6), energy_kwh=10, status=status)
            add_slots(cursor, rid, p2, at(1, 15 * index), 1)
            add_plan(cursor, cluster_id, rid)
            requests[status] = (user_id, rid)

        user_id, rid = add_request(cursor, cluster_id, station_id, arrival=at(0, 5),
                                   departure=at(6), energy_kwh=10, shortfall_kwh=6.5, status="DONE")
        add_slots(cursor, rid, p2, at(4), 4)
        add_session(cursor, rid, p2, at(4, 15), at(4, 45), 3.5, 5670, stop_reason="USER_STOPPED")
        cursor.execute("UPDATE charging_session SET soc_end = 28.5 WHERE request_id = %s", (rid,))
        add_plan(cursor, cluster_id, rid)
        requests["DONE"] = (user_id, rid)
    db_conn.commit()
    return {"host": host, "station_id": station_id, "requests": requests}


def request_schedule(station, status):
    user_id, request_id = station["requests"][status]
    as_user(AuthUser(user_id, "USER", "u@sharegrid.vn", "Khách"))
    response = CLIENT.get(f"/api/v1/requests/{request_id}/schedule")
    assert response.status_code == 200, response.text
    return response.json()


def test_open_request_keeps_its_planned_schedule(station):
    body = request_schedule(station, "SCHEDULED")

    assert body["schedule_active"] is True
    assert body["figures_source"] == "SCHEDULE"
    assert len(body["slots"]) == 4
    assert body["fulfillment_pct"] == 100.0


@pytest.mark.parametrize("status", RELEASED)
def test_released_request_has_no_live_schedule_and_no_planned_figures(station, status):
    body = request_schedule(station, status)

    assert body["status"] == status
    assert body["schedule_active"] is False
    assert body["figures_source"] is None
    assert body["slots"] == []
    for key in ("expected_soc", "fulfillment_pct", "estimated_cost_vnd", "reference_cost_vnd",
                "savings_vnd", "shortfall_kwh"):
        assert body[key] is None, key
        assert body["summary"][key] is None, key
    for key in ("explanation", "solver_status", "algorithm"):
        assert key not in body


def test_done_request_reports_figures_from_its_charging_session(station):
    body = request_schedule(station, "DONE")

    assert body["schedule_active"] is False
    assert body["figures_source"] == "SESSION"
    assert body["actual"]["energy_delivered_kwh"] == pytest.approx(3.5)
    assert body["actual"]["soc_end"] == pytest.approx(28.5)
    assert body["actual"]["cost_energy_vnd"] == pytest.approx(5670)
    assert body["actual"]["stop_reason"] == "USER_STOPPED"
    assert body["actual"]["is_simulated"] is True
    assert body["fulfillment_pct"] == 35.0
    assert body["shortfall_kwh"] == pytest.approx(6.5)
    assert body["expected_soc"] is None
    assert body["estimated_cost_vnd"] is None
    assert body["actual_cost_vnd"] == pytest.approx(5670)
    assert body["soc_end"] == pytest.approx(28.5)
    assert body["reference_cost_vnd"] == pytest.approx(5670)
    assert body["savings_vnd"] == pytest.approx(0)
    assert [slot["slot_start"] for slot in body["slots"]] == [
        "2026-11-20T04:15:00+07:00", "2026-11-20T04:30:00+07:00",
    ]
    assert "explanation" not in body


def test_station_schedule_lists_only_slots_of_requests_still_in_effect(station):
    as_user(station["host"])

    response = CLIENT.get(f"/api/v1/host/stations/{station['station_id']}/schedule")

    assert response.status_code == 200, response.text
    slots = response.json()["slots"]
    requests = station["requests"]
    assert {slot["request_id"] for slot in slots} == {requests["SCHEDULED"][1], requests["DONE"][1]}
    assert {slot["request_status"] for slot in slots} == {"SCHEDULED", "DONE"}
    assert {slot["port_code"] for slot in slots} == {"P1", "P2"}
    assert len(slots) == 6


def test_monthly_peak_ignores_slots_of_released_requests(station):
    as_user(station["host"])

    response = CLIENT.get("/api/v1/host/reports/monthly",
                          params={"station_id": station["station_id"], "month": "2026-11"})

    assert response.status_code == 200, response.text
    peak = response.json()["peak"]
    assert peak["peak_kw"] == 7.0
    assert peak["peak_slot_start"] == "2026-11-20T01:00:00+07:00"


def test_session_energy_counts_only_the_part_of_the_slot_after_check_in(db_conn):
    start = datetime(2026, 11, 20, 10, 0, tzinfo=TZ)
    check_in = start + timedelta(minutes=7, seconds=30)
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        _user_id, request_id = add_request(cursor, cluster_id, station_id, arrival=start,
                                           departure=start + timedelta(hours=3), energy_kwh=20,
                                           status="CHARGING")
        add_slots(cursor, request_id, port_id, start, 8)
        cursor.execute("UPDATE schedule SET unit_price_vnd = 2000 WHERE request_id = %s", (request_id,))
        cursor.execute(
            "INSERT INTO charging_session (request_id, port_id, start_time, soc_start, status, is_simulated) "
            "VALUES (%s, %s, %s, 20, 'IN_PROGRESS', FALSE)",
            (request_id, port_id, check_in),
        )
        result = sessions.transition(cursor, request_id, "STOP", at=start + timedelta(minutes=30),
                                     enqueue=False)
        cursor.execute(
            "SELECT energy_kwh, cost_energy_vnd, soc_end FROM charging_session WHERE request_id = %s",
            (request_id,),
        )
        energy, cost, soc_end = cursor.fetchone()
        cursor.execute("SELECT eta, shortfall_kwh FROM charging_request WHERE request_id = %s",
                       (request_id,))
        eta, shortfall = cursor.fetchone()
    db_conn.rollback()

    assert result.status == "DONE"
    assert energy == Decimal("2.625")
    assert cost == Decimal("5250.00")
    efficiency = Decimal(eta or "0.90")
    expected_soc = (Decimal(20) + Decimal("2.625") * efficiency / Decimal("37.23") * 100).quantize(Decimal("0.01"))
    assert soc_end == expected_soc
    assert shortfall == Decimal("17.375")


def test_cancel_releases_the_slot_already_under_way(db_conn):
    now = datetime.now(TZ)
    current = now.replace(minute=now.minute - now.minute % 15, second=0, microsecond=0)
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(cursor, cluster_id, station_id,
                                          arrival=current - timedelta(minutes=15),
                                          departure=current + timedelta(hours=2), status="CONFIRMED")
        add_slots(cursor, request_id, port_id, current - timedelta(minutes=15), 4)
    db_conn.commit()
    as_user(AuthUser(user_id, "USER", "u@sharegrid.vn", "Khách"))

    response = CLIENT.post(f"/api/v1/requests/{request_id}/cancel")

    assert response.status_code == 200, response.text
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT slot_start FROM schedule WHERE request_id = %s AND is_active ORDER BY slot_start",
            (request_id,),
        )
        active = [row[0] for row in cursor.fetchall()]
    db_conn.commit()
    assert active == [current - timedelta(minutes=15)]
