"""Ticket 11 (EV-T08): vòng đời phiên sạc — /stop, /complete, /late, /progress, sweeper,
simulator năng lượng và job PERIODIC 15'. Chạy trên PostgreSQL thật.

Không có telemetry: năng lượng đã nạp là ước tính theo lịch đã commit (``is_simulated``).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from backend import sessions
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.tests.test_tariff_book import (
    add_cluster, add_request, add_slots, add_station_with_port, add_tariffs,
)


TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CLIENT = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


def floor15(instant):
    return instant.replace(minute=instant.minute - instant.minute % 15, second=0, microsecond=0)


def as_user(user_id, role="USER"):
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, role, "u@sharegrid.vn", "Khách")


@pytest.fixture
def site(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
    db_conn.commit()
    return {"cluster_id": cluster_id, "station_id": station_id, "port_id": port_id}


def start_session(cursor, request_id, port_id, start_time, soc_start=20):
    cursor.execute(
        "INSERT INTO charging_session (request_id, port_id, start_time, soc_start, status, is_simulated) "
        "VALUES (%s, %s, %s, %s, 'IN_PROGRESS', FALSE) RETURNING session_id",
        (request_id, port_id, start_time, soc_start),
    )
    return cursor.fetchone()[0]


def fetch(db_conn, query, params=()):
    with db_conn.cursor() as cursor:
        cursor.execute(query, params)
        rows = cursor.fetchall()
    db_conn.commit()
    return rows


@pytest.fixture
def charging(db_conn, site):
    """Xe đang sạc từ 45 phút trước ở 7 kW; lịch còn 4 slot tương lai. Cần 20 kWh."""
    now = datetime.now(TZ)
    started = floor15(now) - timedelta(minutes=45)
    with db_conn.cursor() as cursor:
        user_id, request_id = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=started,
            departure=started + timedelta(hours=3), energy_kwh=20, status="CHARGING",
        )
        add_slots(cursor, request_id, site["port_id"], started, 8)
        session_id = start_session(cursor, request_id, site["port_id"], started)
    db_conn.commit()
    return {**site, "user_id": user_id, "request_id": request_id, "session_id": session_id,
            "started": started}


def test_stopping_a_charging_request_closes_the_session_with_simulated_energy(charging, db_conn):
    as_user(charging["user_id"])

    response = CLIENT.post(f"/api/v1/requests/{charging['request_id']}/stop")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "DONE"
    assert body["stop_reason"] == "USER_STOPPED"
    assert body["is_simulated"] is True
    # 3 slot đã xong ở 7 kW = 5,25 kWh, cộng phần đã qua của slot hiện tại (≤ 1,75 kWh).
    assert 5.25 <= body["energy_kwh"] <= 7.0
    assert isinstance(body["job_id"], int)
    [(status, end_time, energy, stop_reason, simulated, soc_end)] = fetch(
        db_conn,
        "SELECT status, end_time, energy_kwh, stop_reason, is_simulated, soc_end "
        "FROM charging_session WHERE session_id = %s",
        (charging["session_id"],),
    )
    assert status == "COMPLETED"
    assert end_time is not None
    assert float(energy) == pytest.approx(body["energy_kwh"], abs=1e-6)
    assert stop_reason == "USER_STOPPED"
    assert simulated is True
    assert float(soc_end) > 20
    [(request_status,)] = fetch(
        db_conn, "SELECT status FROM charging_request WHERE request_id = %s", (charging["request_id"],)
    )
    assert request_status == "DONE"
    future = fetch(
        db_conn,
        "SELECT COUNT(*) FROM schedule WHERE request_id = %s AND is_active AND slot_start > now()",
        (charging["request_id"],),
    )
    assert future == [(0,)]


def test_completing_a_charging_request_records_completed_reason(charging, db_conn):
    as_user(charging["user_id"])

    response = CLIENT.post(f"/api/v1/requests/{charging['request_id']}/complete")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "DONE"
    assert response.json()["stop_reason"] == "COMPLETED"
    [(reason, status)] = fetch(
        db_conn, "SELECT stop_reason, status FROM charging_session WHERE session_id = %s",
        (charging["session_id"],),
    )
    assert (reason, status) == ("COMPLETED", "COMPLETED")


@pytest.mark.parametrize("status", ["SCHEDULED", "DONE", "CANCELLED", "NO_SHOW"])
def test_stopping_a_request_that_is_not_charging_is_rejected_with_a_code(site, db_conn, status):
    arrival = floor15(datetime.now(TZ)) + timedelta(hours=1)
    with db_conn.cursor() as cursor:
        user_id, request_id = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=arrival,
            departure=arrival + timedelta(hours=2), status=status,
        )
    db_conn.commit()
    as_user(user_id)

    response = CLIENT.post(f"/api/v1/requests/{request_id}/stop")

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "INVALID_TRANSITION"
    assert status in detail["message"]
    assert detail["details"] == {
        "request_id": request_id, "status": status, "action": "STOP", "allowed_from": ["CHARGING"],
    }
    [(unchanged,)] = fetch(db_conn, "SELECT status FROM charging_request WHERE request_id = %s", (request_id,))
    assert unchanged == status


def test_another_users_request_cannot_be_stopped(charging, db_conn):
    as_user(charging["user_id"] + 999)

    response = CLIENT.post(f"/api/v1/requests/{charging['request_id']}/stop")

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "REQUEST_NOT_FOUND"
    [(status,)] = fetch(
        db_conn, "SELECT status FROM charging_request WHERE request_id = %s", (charging["request_id"],)
    )
    assert status == "CHARGING"


def test_sweeper_marks_no_show_after_grace_and_releases_future_slots(site, db_conn):
    now = datetime.now(TZ)
    late_arrival = floor15(now) - timedelta(minutes=30)
    recent_arrival = now - timedelta(minutes=5)
    with db_conn.cursor() as cursor:
        absent_user, absent = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=late_arrival,
            departure=late_arrival + timedelta(hours=3), status="CONFIRMED",
        )
        add_slots(cursor, absent, site["port_id"], late_arrival, 8)
        _, within_grace = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=recent_arrival,
            departure=recent_arrival + timedelta(hours=3), status="SCHEDULED",
        )
    db_conn.commit()

    report = sessions.sweep(grace_minutes=15)

    assert report.no_show == [absent]
    statuses = dict(fetch(
        db_conn, "SELECT request_id, status FROM charging_request WHERE request_id = ANY(%s)",
        ([absent, within_grace],),
    ))
    assert statuses == {absent: "NO_SHOW", within_grace: "SCHEDULED"}
    assert fetch(
        db_conn,
        "SELECT COUNT(*) FROM schedule WHERE request_id = %s AND is_active "
        "AND slot_start + INTERVAL '15 minutes' > now()",
        (absent,),
    ) == [(0,)]
    [(user_id, kind, body)] = fetch(
        db_conn, "SELECT user_id, type, body FROM notification WHERE request_id = %s", (absent,),
    )
    assert (user_id, kind) == (absent_user, "NO_SHOW")
    assert f"#{absent}" in body
    [(trigger, request_ids)] = fetch(
        db_conn, "SELECT trigger_type, request_ids FROM optimization_job "
        "WHERE cluster_id = %s AND status = 'QUEUED'", (site["cluster_id"],),
    )
    assert trigger == "SWEEP" and request_ids == [absent]


def test_simulator_records_energy_of_completed_slots_on_the_open_session(charging, db_conn):
    report = sessions.sweep(grace_minutes=15)

    assert report.energy_updated == 1 and report.done == []
    [(energy, simulated, status, end_time)] = fetch(
        db_conn, "SELECT energy_kwh, is_simulated, status, end_time FROM charging_session "
        "WHERE session_id = %s", (charging["session_id"],),
    )
    # 3 slot đã xong × 7 kW × 0,25 h; slot đang chạy chưa tính (AI đóng băng nó).
    assert float(energy) == pytest.approx(5.25)
    assert simulated is True
    assert (status, end_time) == ("IN_PROGRESS", None)


def test_sweeper_closes_a_session_at_departure_with_the_energy_of_its_slots(site, db_conn):
    arrival = floor15(datetime.now(TZ)) - timedelta(hours=3)
    departure = arrival + timedelta(hours=2, minutes=30)
    with db_conn.cursor() as cursor:
        user_id, request_id = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=arrival, departure=departure,
            energy_kwh=20, status="CHARGING",
        )
        add_slots(cursor, request_id, site["port_id"], arrival, 8)  # 8 × 1,75 = 14 kWh
        session_id = start_session(cursor, request_id, site["port_id"], arrival)
    db_conn.commit()

    report = sessions.sweep(grace_minutes=15)

    assert report.done == [request_id]
    [(status, end_time, energy, reason)] = fetch(
        db_conn, "SELECT status, end_time, energy_kwh, stop_reason FROM charging_session "
        "WHERE session_id = %s", (session_id,),
    )
    assert status == "COMPLETED"
    assert end_time == departure
    assert float(energy) == pytest.approx(14.0)
    assert reason == "DEPARTURE_REACHED"
    [(request_status, shortfall)] = fetch(
        db_conn, "SELECT status, shortfall_kwh FROM charging_request WHERE request_id = %s", (request_id,),
    )
    assert request_status == "DONE" and float(shortfall) == pytest.approx(6.0)
    [(owner, kind, body)] = fetch(
        db_conn, "SELECT user_id, type, body FROM notification WHERE request_id = %s", (request_id,),
    )
    assert (owner, kind) == (user_id, "SESSION_DONE")
    assert "14,00 kWh" in body and "thiếu 6,00 kWh" in body and "Mô phỏng" in body


def test_sweeper_finishes_a_session_once_the_requested_energy_is_delivered(site, db_conn):
    started = floor15(datetime.now(TZ)) - timedelta(minutes=45)
    with db_conn.cursor() as cursor:
        _, request_id = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=started,
            departure=started + timedelta(hours=4), energy_kwh=3.5, status="CHARGING",
        )
        add_slots(cursor, request_id, site["port_id"], started, 2)  # 2 × 1,75 = 3,5 kWh
        session_id = start_session(cursor, request_id, site["port_id"], started)
    db_conn.commit()

    report = sessions.sweep(grace_minutes=15)

    assert report.done == [request_id]
    [(energy, soc_end, reason)] = fetch(
        db_conn, "SELECT energy_kwh, soc_end, stop_reason FROM charging_session WHERE session_id = %s",
        (session_id,),
    )
    assert float(energy) == pytest.approx(3.5)
    # 20 % + 3,5 kWh × 0,90 / 37,23 kWh = 28,46 %
    assert float(soc_end) == pytest.approx(28.46)
    assert reason == "ENERGY_DELIVERED"


def test_sweeper_closes_pending_requests_that_were_never_scheduled_before_departure(site, db_conn):
    arrival = floor15(datetime.now(TZ)) - timedelta(hours=2)
    with db_conn.cursor() as cursor:
        _, request_id = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=arrival,
            departure=arrival + timedelta(hours=1), status="PENDING",
        )
    db_conn.commit()

    report = sessions.sweep(grace_minutes=15)

    assert report.expired == [request_id]
    assert fetch(db_conn, "SELECT status FROM charging_request WHERE request_id = %s", (request_id,)) == [("FAILED",)]
    assert fetch(db_conn, "SELECT type FROM notification WHERE request_id = %s", (request_id,)) == [("REQUEST_EXPIRED",)]


@pytest.fixture
def booked(db_conn, site):
    """Lịch xác nhận, giờ đến sau 1 giờ, 8 slot từ giờ đến; giờ rời sau 3 giờ."""
    arrival = floor15(datetime.now(TZ)) + timedelta(hours=1)
    with db_conn.cursor() as cursor:
        user_id, request_id = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=arrival,
            departure=arrival + timedelta(hours=2), status="CONFIRMED",
        )
        add_slots(cursor, request_id, site["port_id"], arrival, 8)
    db_conn.commit()
    return {**site, "user_id": user_id, "request_id": request_id, "arrival": arrival}


def test_reporting_a_late_arrival_moves_the_arrival_and_releases_slots_before_it(booked, db_conn):
    as_user(booked["user_id"])

    response = CLIENT.post(f"/api/v1/requests/{booked['request_id']}/late", json={"delay_minutes": 20})

    assert response.status_code == 200, response.text
    body = response.json()
    new_arrival = booked["arrival"] + timedelta(minutes=20)
    assert body["status"] == "CONFIRMED"
    assert datetime.fromisoformat(body["previous_arrival_time"]) == booked["arrival"]
    assert datetime.fromisoformat(body["arrival_time"]) == new_arrival
    assert body["arrival_time"].endswith("+07:00")
    assert body["freed_slots"] == 2  # slot đầu và slot chứa giờ đến mới
    assert body["reoptimize"]["status"] == "QUEUED" and isinstance(body["job_id"], int)
    assert fetch(
        db_conn, "SELECT arrival_time FROM charging_request WHERE request_id = %s", (booked["request_id"],),
    ) == [(new_arrival,)]
    assert fetch(
        db_conn, "SELECT MIN(slot_start) FROM schedule WHERE request_id = %s AND is_active",
        (booked["request_id"],),
    ) == [(booked["arrival"] + timedelta(minutes=30),)]
    [(trigger,)] = fetch(
        db_conn, "SELECT trigger_type FROM optimization_job WHERE job_id = %s", (body["job_id"],),
    )
    assert trigger == "LATE_ARRIVAL"


def test_late_arrival_accepts_an_explicit_eta(booked):
    as_user(booked["user_id"])
    eta = booked["arrival"] + timedelta(minutes=45)

    response = CLIENT.post(
        f"/api/v1/requests/{booked['request_id']}/late", json={"new_arrival_time": eta.isoformat()},
    )

    assert response.status_code == 200, response.text
    assert datetime.fromisoformat(response.json()["arrival_time"]) == eta


@pytest.mark.parametrize("payload", [
    {"delay_minutes": 120},  # tới đúng giờ rời
    {"new_arrival_time": "2020-01-01T08:00:00+07:00"},  # sớm hơn giờ đến cũ
])
def test_late_arrival_outside_the_window_is_rejected(booked, payload, db_conn):
    as_user(booked["user_id"])

    response = CLIENT.post(f"/api/v1/requests/{booked['request_id']}/late", json=payload)

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "LATE_ARRIVAL_INVALID"
    assert set(detail["details"]) >= {"arrival_time", "departure_time", "new_arrival_time"}
    assert fetch(
        db_conn, "SELECT arrival_time FROM charging_request WHERE request_id = %s", (booked["request_id"],),
    ) == [(booked["arrival"],)]


def test_late_arrival_needs_exactly_one_of_delay_or_eta(booked):
    as_user(booked["user_id"])

    assert CLIENT.post(f"/api/v1/requests/{booked['request_id']}/late", json={}).status_code == 422
    both = {"delay_minutes": 15, "new_arrival_time": booked["arrival"].isoformat()}
    assert CLIENT.post(f"/api/v1/requests/{booked['request_id']}/late", json=both).status_code == 422


def test_late_arrival_is_rejected_once_charging(charging):
    as_user(charging["user_id"])

    response = CLIENT.post(f"/api/v1/requests/{charging['request_id']}/late", json={"delay_minutes": 15})

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "INVALID_TRANSITION"


def test_progress_of_a_charging_request_is_a_labelled_estimate_from_the_schedule(charging):
    as_user(charging["user_id"])

    response = CLIENT.get(f"/api/v1/requests/{charging['request_id']}/progress")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "CHARGING"
    assert body["session_id"] == charging["session_id"]
    assert body["port_id"] == charging["port_id"] and body["port_code"] == "P1"
    assert body["is_simulated"] is True and body["source"] == "SCHEDULE_ESTIMATE"
    assert body["energy_needed_kwh"] == pytest.approx(20)
    assert 5.25 <= body["energy_delivered_kwh"] <= 7.0
    assert body["remaining_kwh"] == pytest.approx(20 - body["energy_delivered_kwh"], abs=1e-4)
    assert 20 < body["soc_estimated"] < 80 and body["soc_target"] == 80
    assert body["power_kw"] == pytest.approx(7)
    # Lịch còn tới hết slot thứ 8 (bắt đầu + 2 giờ).
    finish = charging["started"] + timedelta(hours=2)
    assert datetime.fromisoformat(body["estimated_finish_time"]) == finish
    assert body["estimated_finish_time"].endswith("+07:00")
    assert 60 <= body["time_remaining_minutes"] <= 75
    assert datetime.fromisoformat(body["as_of"]).tzinfo is not None


def test_progress_before_check_in_has_no_session_and_no_energy(booked):
    as_user(booked["user_id"])

    body = CLIENT.get(f"/api/v1/requests/{booked['request_id']}/progress").json()

    assert body["status"] == "CONFIRMED"
    assert body["session_id"] is None
    assert body["energy_delivered_kwh"] == 0
    assert body["soc_estimated"] == 20
    assert body["power_kw"] == 0
    assert datetime.fromisoformat(body["estimated_finish_time"]) == booked["arrival"] + timedelta(hours=2)


def test_progress_after_stopping_reports_the_closed_session(charging):
    as_user(charging["user_id"])
    stopped = CLIENT.post(f"/api/v1/requests/{charging['request_id']}/stop").json()

    body = CLIENT.get(f"/api/v1/requests/{charging['request_id']}/progress").json()

    assert body["status"] == "DONE"
    assert body["energy_delivered_kwh"] == pytest.approx(stopped["energy_kwh"])
    assert body["soc_estimated"] == pytest.approx(stopped["soc_end"])
    assert body["stop_reason"] == "USER_STOPPED"
    assert body["end_time"] is not None
    assert body["time_remaining_minutes"] == 0 and body["estimated_finish_time"] is None


def test_progress_of_another_users_request_is_not_found(charging):
    as_user(charging["user_id"] + 999)

    response = CLIENT.get(f"/api/v1/requests/{charging['request_id']}/progress")

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "REQUEST_NOT_FOUND"


def test_periodic_job_is_queued_once_per_15_minute_slot_for_clusters_with_active_requests(booked, db_conn):
    with db_conn.cursor() as cursor:
        quiet_cluster = add_cluster(cursor, "Sơn Trà – Ven biển")
    db_conn.commit()

    first = sessions.enqueue_periodic()
    again = sessions.enqueue_periodic()

    assert list(first) == [booked["cluster_id"]]
    assert again == {}
    [(job_id, trigger, status)] = fetch(
        db_conn, "SELECT job_id, trigger_type, status FROM optimization_job WHERE cluster_id = %s",
        (booked["cluster_id"],),
    )
    assert (job_id, trigger, status) == (first[booked["cluster_id"]], "PERIODIC", "QUEUED")
    assert fetch(
        db_conn, "SELECT COUNT(*) FROM outbox_event WHERE event_type = 'PERIODIC'",
    ) == [(1,)]
    assert fetch(
        db_conn, "SELECT COUNT(*) FROM optimization_job WHERE cluster_id = %s", (quiet_cluster,),
    ) == [(0,)]


def test_worker_maintenance_runs_the_sweeper_and_the_periodic_job(site, db_conn):
    from backend import worker

    arrival = floor15(datetime.now(TZ)) - timedelta(minutes=30)
    with db_conn.cursor() as cursor:
        _, absent = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=arrival,
            departure=arrival + timedelta(hours=3), status="SCHEDULED",
        )
    db_conn.commit()

    report = worker.run_maintenance()

    assert report.sweep.no_show == [absent]
    assert fetch(db_conn, "SELECT status FROM charging_request WHERE request_id = %s", (absent,)) == [("NO_SHOW",)]
    # Request vừa NO_SHOW không còn active → không có job PERIODIC cho cụm.
    assert report.periodic_jobs == {}


def test_unverifying_a_station_stops_its_charging_sessions(charging, db_conn):
    with db_conn.cursor() as cursor:
        cursor.execute("INSERT INTO app_user (role, full_name, email) VALUES ('ADMIN', 'QTV', 'admin@sharegrid.vn') RETURNING user_id")
        admin_id = cursor.fetchone()[0]
    db_conn.commit()
    as_user(admin_id, "ADMIN")

    response = CLIENT.patch(f"/api/v1/admin/stations/{charging['station_id']}/verify", json={"verified": False})

    assert response.status_code == 200, response.text
    assert response.json()["stopped_request_ids"] == [charging["request_id"]]
    [(status, reason, energy, end_time)] = fetch(
        db_conn, "SELECT status, stop_reason, energy_kwh, end_time FROM charging_session WHERE session_id = %s",
        (charging["session_id"],),
    )
    assert (status, reason) == ("COMPLETED", "STATION_UNAVAILABLE")
    assert float(energy) >= 5.25 and end_time is not None
    assert fetch(
        db_conn, "SELECT status FROM charging_request WHERE request_id = %s", (charging["request_id"],),
    ) == [("DONE",)]
    [(kind, body)] = fetch(
        db_conn, "SELECT type, body FROM notification WHERE request_id = %s", (charging["request_id"],),
    )
    assert kind == "STATION_UNAVAILABLE" and "tạm ngừng" in body
