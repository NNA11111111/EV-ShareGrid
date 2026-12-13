"""Ticket 19 (EV-T13): walk-in, hàng chờ ảo theo trạm, giữ cổng khi tới lượt. PostgreSQL thật.

Walk-in đi đúng đường đặt lịch (``POST /requests``: kiểm bốn điều kiện, idempotency, xếp job),
chỉ khác ``arrival_time = bây giờ`` và thêm chỗ trong hàng chờ của trạm.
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
from backend.tests.test_tariff_book import add_cluster, add_request, add_slots, add_tariffs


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


def as_user(user_id):
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "Khách")


def fetch(db_conn, query, params=()):
    with db_conn.cursor() as cursor:
        cursor.execute(query, params)
        rows = cursor.fetchall()
    db_conn.commit()
    return rows


def add_station(cursor, cluster_id, port_codes=("P1",), connector="Type2"):
    cursor.execute(
        "INSERT INTO charging_station (cluster_id, name, address, province, status, verified, "
        "station_power_kw, lat, lng) VALUES (%s, 'ShareGrid Bạch Đằng', 'Bạch Đằng', 'Đà Nẵng', "
        "'ACTIVE', TRUE, 22, 16.07, 108.22) RETURNING station_id",
        (cluster_id,),
    )
    station_id = cursor.fetchone()[0]
    ports = []
    for code in port_codes:
        cursor.execute(
            "INSERT INTO port (station_id, port_code, connector_type, control_type, min_power_kw, "
            "max_power_kw) VALUES (%s, %s, %s, 'CONTINUOUS', 0, 7) RETURNING port_id",
            (station_id, code, connector),
        )
        ports.append(cursor.fetchone()[0])
    return station_id, ports


def add_driver(cursor, tag, connector="Type2"):
    cursor.execute(
        "INSERT INTO app_user (role, full_name, email) VALUES ('USER', 'Khách vãng lai', %s) "
        "RETURNING user_id",
        (f"walkin-{tag}@sharegrid.vn",),
    )
    user_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO vehicle_model (brand, model_name, vehicle_type, connector_type, battery_kwh, max_kw) "
        "VALUES ('VinFast', 'VF 5 Plus', 'CAR', %s, 37.23, 11) RETURNING model_id",
        (connector,),
    )
    model_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO vehicle (user_id, model_id, plate_number) VALUES (%s, %s, %s) RETURNING vehicle_id",
        (user_id, model_id, f"43A-9{abs(hash(tag)) % 10000:04d}"),
    )
    return user_id, cursor.fetchone()[0]


@pytest.fixture
def site(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, ports = add_station(cursor, cluster_id)
    db_conn.commit()
    return {"cluster_id": cluster_id, "station_id": station_id, "port_id": ports[0]}


@pytest.fixture
def full_station(db_conn, site):
    """Cổng P1 duy nhất đang có xe sạc: bắt đầu 45' trước, lịch 8 slot (tới mốc hiện tại + 75')."""
    started = floor15(datetime.now(TZ)) - timedelta(minutes=45)
    with db_conn.cursor() as cursor:
        occupant_user, occupant = add_request(
            cursor, site["cluster_id"], site["station_id"], arrival=started,
            departure=started + timedelta(hours=3), energy_kwh=20, status="CHARGING",
        )
        add_slots(cursor, occupant, site["port_id"], started, 8)
        cursor.execute(
            "INSERT INTO charging_session (request_id, port_id, start_time, soc_start, status, is_simulated) "
            "VALUES (%s, %s, %s, 20, 'IN_PROGRESS', FALSE)",
            (occupant, site["port_id"], started),
        )
    db_conn.commit()
    return {**site, "occupant": occupant, "occupant_user": occupant_user,
            "occupied_until": started + timedelta(hours=2)}


def walk_in(user_id, vehicle_id, station_id, *, hours=3, key="walkin-1", **extra):
    as_user(user_id)
    body = {
        "user_id": user_id, "vehicle_id": vehicle_id, "station_id": station_id,
        "departure_time": (datetime.now(TZ) + timedelta(hours=hours)).isoformat(),
        "soc_now": 20, "soc_target": 80, "idempotency_key": key, **extra,
    }
    return CLIENT.post("/api/v1/requests/walk-in", json=body)


def test_walk_in_at_a_full_station_waits_in_the_virtual_queue_with_an_eta(full_station, db_conn):
    with db_conn.cursor() as cursor:
        user_id, vehicle_id = add_driver(cursor, "a")
    db_conn.commit()

    response = walk_in(user_id, vehicle_id, full_station["station_id"])

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "QUEUED"
    assert isinstance(body["request_id"], int) and isinstance(body["job_id"], int)
    queue = body["walk_in"]
    assert queue["state"] == "WAITING"
    assert queue["position"] == 1
    assert queue["held_port_id"] is None and queue["hold_expires_at"] is None
    # Cổng duy nhất rảnh khi lịch của xe đang sạc kết thúc.
    assert queue["eta"] == full_station["occupied_until"].isoformat()
    assert queue["eta_source"] == "ESTIMATE"
    [(arrival, status)] = fetch(
        db_conn, "SELECT arrival_time, status FROM charging_request WHERE request_id = %s",
        (body["request_id"],),
    )
    assert status == "PENDING"
    assert abs((arrival - datetime.now(TZ)).total_seconds()) < 60


def test_freeing_the_port_holds_it_for_the_head_of_the_queue(full_station, db_conn):
    with db_conn.cursor() as cursor:
        first_user, first_vehicle = add_driver(cursor, "first")
        second_user, second_vehicle = add_driver(cursor, "second")
    db_conn.commit()
    first = walk_in(first_user, first_vehicle, full_station["station_id"], key="k1").json()
    second = walk_in(second_user, second_vehicle, full_station["station_id"], key="k2").json()
    assert (first["walk_in"]["position"], second["walk_in"]["position"]) == (1, 2)

    as_user(full_station["occupant_user"])
    stopped = CLIENT.post(f"/api/v1/requests/{full_station['occupant']}/stop")
    assert stopped.status_code == 200, stopped.text

    as_user(first_user)
    head = CLIENT.get(f"/api/v1/requests/{first['request_id']}/walk-in")
    assert head.status_code == 200, head.text
    held = head.json()["walk_in"]
    assert held["state"] == "HELD"
    assert held["held_port_id"] == full_station["port_id"]
    assert held["port_code"] == "P1"
    expires = datetime.fromisoformat(held["hold_expires_at"])
    assert timedelta(minutes=14) < expires - datetime.now(TZ) <= timedelta(minutes=20)
    [(kind, body)] = fetch(
        db_conn, "SELECT type, body FROM notification WHERE request_id = %s", (first["request_id"],),
    )
    assert kind == "WALKIN_PORT_HELD"
    assert "P1" in body
    as_user(second_user)
    behind = CLIENT.get(f"/api/v1/requests/{second['request_id']}/walk-in").json()["walk_in"]
    assert behind["state"] == "WAITING"
    assert behind["position"] == 1


def test_walk_in_with_a_free_port_is_held_at_once_and_the_snapshot_locks_that_port(site, db_conn):
    from backend.ai_contract import build_cluster_snapshot

    with db_conn.cursor() as cursor:
        user_id, vehicle_id = add_driver(cursor, "free")
    db_conn.commit()

    response = walk_in(user_id, vehicle_id, site["station_id"])

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["walk_in"]["state"] == "HELD"
    assert body["walk_in"]["held_port_id"] == site["port_id"]
    assert body["walk_in"]["position"] is None
    with db_conn.cursor() as cursor:
        snapshot = build_cluster_snapshot(cursor, site["cluster_id"], 1, snapshot_time=datetime.now(TZ))
    db_conn.rollback()
    [request] = [r for r in snapshot["requests"] if int(r["request_id"]) == body["request_id"]]
    assert int(request["locked_port_id"]) == site["port_id"]


def test_an_expired_hold_becomes_no_show_and_the_port_passes_to_the_next_in_line(full_station, db_conn):
    with db_conn.cursor() as cursor:
        first_user, first_vehicle = add_driver(cursor, "late")
        second_user, second_vehicle = add_driver(cursor, "next")
    db_conn.commit()
    first = walk_in(first_user, first_vehicle, full_station["station_id"], key="k1").json()
    second = walk_in(second_user, second_vehicle, full_station["station_id"], key="k2").json()
    as_user(full_station["occupant_user"])
    assert CLIENT.post(f"/api/v1/requests/{full_station['occupant']}/stop").status_code == 200

    report = sessions.sweep(datetime.now(TZ) + timedelta(minutes=21))

    assert report.no_show == [first["request_id"]]
    rows = dict(
        (request_id, (status, walkin_status, held_port_id))
        for request_id, status, walkin_status, held_port_id in fetch(
            db_conn,
            "SELECT request_id, status, walkin_status, held_port_id FROM charging_request "
            "WHERE request_id = ANY(%s)",
            ([first["request_id"], second["request_id"]],),
        )
    )
    assert rows[first["request_id"]][:2] == ("NO_SHOW", "EXPIRED")
    assert rows[second["request_id"]] == ("PENDING", "HELD", full_station["port_id"])


def test_sweeper_does_not_mark_a_waiting_walk_in_as_no_show(full_station, db_conn):
    with db_conn.cursor() as cursor:
        user_id, vehicle_id = add_driver(cursor, "patient")
    db_conn.commit()
    waiting = walk_in(user_id, vehicle_id, full_station["station_id"]).json()
    with db_conn.cursor() as cursor:  # solver đã xếp tạm một khung sau khi cổng hết lịch
        cursor.execute("UPDATE charging_request SET status = 'SCHEDULED' WHERE request_id = %s",
                       (waiting["request_id"],))
    db_conn.commit()

    report = sessions.sweep(datetime.now(TZ) + timedelta(minutes=30))

    assert waiting["request_id"] not in report.no_show
    [(status, walkin_status)] = fetch(
        db_conn, "SELECT status, walkin_status FROM charging_request WHERE request_id = %s",
        (waiting["request_id"],),
    )
    assert (status, walkin_status) == ("SCHEDULED", "WAITING")


def test_walk_in_goes_through_the_same_booking_checks(site, db_conn):
    with db_conn.cursor() as cursor:
        user_id, vehicle_id = add_driver(cursor, "ccs", connector="CCS2")
    db_conn.commit()

    response = walk_in(user_id, vehicle_id, site["station_id"])

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "CONNECTOR_MISMATCH"
    assert fetch(db_conn, "SELECT COUNT(*) FROM charging_request WHERE user_id = %s", (user_id,)) == [(0,)]


def test_resending_a_walk_in_with_the_same_key_returns_the_same_request(full_station, db_conn):
    with db_conn.cursor() as cursor:
        user_id, vehicle_id = add_driver(cursor, "retry")
    db_conn.commit()
    departure = (datetime.now(TZ) + timedelta(hours=3)).isoformat()

    first = walk_in(user_id, vehicle_id, full_station["station_id"], departure_time=departure)
    again = walk_in(user_id, vehicle_id, full_station["station_id"], departure_time=departure)

    assert first.status_code == again.status_code == 202, again.text
    assert again.json()["request_id"] == first.json()["request_id"]
    assert again.json()["job_id"] == first.json()["job_id"]
    assert again.json()["walk_in"]["position"] == 1
    assert fetch(db_conn, "SELECT COUNT(*) FROM charging_request WHERE user_id = %s", (user_id,)) == [(1,)]


def test_cancelling_a_held_walk_in_passes_the_port_to_the_next_in_line(site, db_conn):
    with db_conn.cursor() as cursor:
        first_user, first_vehicle = add_driver(cursor, "quitter")
        second_user, second_vehicle = add_driver(cursor, "stayer")
    db_conn.commit()
    first = walk_in(first_user, first_vehicle, site["station_id"], key="k1").json()
    second = walk_in(second_user, second_vehicle, site["station_id"], key="k2").json()
    assert (first["walk_in"]["state"], second["walk_in"]["state"]) == ("HELD", "WAITING")

    as_user(first_user)
    assert CLIENT.post(f"/api/v1/requests/{first['request_id']}/cancel").status_code == 200

    as_user(second_user)
    now_held = CLIENT.get(f"/api/v1/requests/{second['request_id']}/walk-in").json()["walk_in"]
    assert now_held["state"] == "HELD"
    assert now_held["held_port_id"] == site["port_id"]


def test_checking_in_seats_the_held_walk_in(site, db_conn):
    with db_conn.cursor() as cursor:
        user_id, vehicle_id = add_driver(cursor, "seated")
    db_conn.commit()
    held = walk_in(user_id, vehicle_id, site["station_id"]).json()
    with db_conn.cursor() as cursor:  # lượt tối ưu đã xếp xe vào cổng được giữ
        cursor.execute("UPDATE charging_request SET status = 'SCHEDULED' WHERE request_id = %s",
                       (held["request_id"],))
        add_slots(cursor, held["request_id"], site["port_id"], floor15(datetime.now(TZ)), 4)
    db_conn.commit()

    as_user(user_id)
    checkin = CLIENT.post(f"/api/v1/requests/{held['request_id']}/checkin")

    assert checkin.status_code == 200, checkin.text
    assert checkin.json()["port_id"] == site["port_id"]
    seated = CLIENT.get(f"/api/v1/requests/{held['request_id']}/walk-in").json()["walk_in"]
    assert seated["state"] == "SEATED"
    assert seated["held_port_id"] is None
