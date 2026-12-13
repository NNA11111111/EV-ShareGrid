"""Ticket 07: trạm không 24h không làm sập snapshot cụm; duyệt trạm dựng thử snapshot;
hủy duyệt trạm thông báo cho request bị ảnh hưởng. Chạy trên PostgreSQL thật."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from backend.auth import AuthUser, get_current_user
from backend import worker
from backend.db import close_pool
from backend.jobs import enqueue_optimization
from backend.main import app
from backend.tests.test_seed_constraints import catalog_frames, seeded_db  # noqa: F401 (fixture)
from backend.tests.test_tariff_book import add_cluster, add_request, add_slots, add_station_with_port, add_tariffs


TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CLIENT = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


def set_hours(cursor, station_id, opens, closes, *, status=None):
    cursor.execute(
        "UPDATE charging_station SET is_24h = FALSE, open_time = %s, close_time = %s WHERE station_id = %s",
        (opens, closes, station_id),
    )
    if status is not None:
        cursor.execute(
            "UPDATE charging_station SET status = %s, verified = %s WHERE station_id = %s",
            (status, status == "ACTIVE", station_id),
        )


def _at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


@pytest.mark.parametrize(
    ("opens", "closes", "snapshot_at", "expected_windows"),
    [
        # Đang mở: từ mốc slot của snapshot tới 22:00, rồi 06:00 sáng mai tới hết horizon 24 h.
        ("06:00", "22:00", _at(10, 10, 7), [(_at(10, 10), _at(10, 22)), (_at(11, 6), _at(11, 10))]),
        # Đã đóng: chỉ còn khung mở cửa sáng hôm sau trong horizon.
        ("06:00", "22:00", _at(10, 23), [(_at(11, 6), _at(11, 22))]),
        # Chưa mở: khung sáng nay.
        ("06:00", "22:00", _at(10, 4, 30), [(_at(10, 6), _at(10, 22))]),
        # Khung qua đêm đang mở từ hôm qua, rồi khung 18:00 tối nay cắt ở hết horizon.
        ("18:00", "02:00", _at(10, 1), [(_at(10, 1), _at(10, 2)), (_at(10, 18), _at(11, 1))]),
    ],
)
def test_snapshot_sends_every_opening_window_of_a_non_24h_station_in_the_horizon(
    db_conn, opens, closes, snapshot_at, expected_windows
):
    """Giờ mở cửa lặp hằng ngày (EV-N01): một khung → open_time/close_time, nhiều khung → open_intervals."""
    from backend.ai_contract import build_cluster_snapshot

    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, _port_id = add_station_with_port(cursor, cluster_id)
        set_hours(cursor, station_id, opens, closes)
        snapshot = build_cluster_snapshot(cursor, cluster_id, 1, snapshot_time=snapshot_at)
    db_conn.rollback()

    station = snapshot["stations"][0]
    if station.get("open_intervals") is not None:
        assert station.get("open_time") is None and station.get("close_time") is None
        windows = [(item["start_time"], item["end_time"]) for item in station["open_intervals"]]
    else:
        windows = [(station["open_time"], station["close_time"])]
    assert [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in windows] == expected_windows


@pytest.fixture
def real_llf(monkeypatch):
    """Giải bằng LLF thật của AI Engine trong tiến trình (không cần OR-Tools/HTTP)."""
    from ai_engine.baselines import solve_llf
    from ai_engine.schemas import OptimizeRequest
    from ai_engine.service import evaluate
    from backend import ai_contract

    snapshots = []

    def call_ai(snapshot):
        snapshots.append(snapshot)
        return evaluate(OptimizeRequest.model_validate(snapshot), solve_llf)

    monkeypatch.setattr(ai_contract, "_call_ai", call_ai)
    return snapshots


def as_admin():
    app.dependency_overrides[get_current_user] = lambda: AuthUser(1, "ADMIN", "admin@sharegrid.vn", "Admin")


def test_verifying_a_06_22_station_then_booking_in_the_cluster_keeps_slots_inside_opening_hours(
    db_conn, real_llf
):
    from backend.ai_contract import optimization_horizon

    horizon_start, horizon_end = optimization_horizon()
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        add_station_with_port(cursor, cluster_id)  # trạm 24h đang chạy trong cụm
        station_id, _port_id = add_station_with_port(cursor, cluster_id)
        set_hours(cursor, station_id, "06:00", "22:00", status="PENDING")
    db_conn.commit()
    as_admin()

    verified = CLIENT.patch(f"/api/v1/admin/stations/{station_id}/verify", json={"verified": True})

    assert verified.status_code == 200, verified.text
    assert verified.json()["status"] == "ACTIVE"
    assert verified.json()["reoptimize"]["status"] == "QUEUED"
    worker.run_until_idle("test-worker")
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT status FROM optimization_job WHERE job_id = %s", (verified.json()["job_id"],))
        assert cursor.fetchone() == ("COMPLETED",)
    db_conn.commit()
    with db_conn.cursor() as cursor:
        _user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=horizon_start, departure=horizon_end,
            energy_kwh=60, status="PENDING",
        )
    db_conn.commit()

    with db_conn.cursor() as cursor:
        enqueue_optimization(cursor, cluster_id, "NEW_BOOKING", request_ids=[request_id])
    db_conn.commit()
    worker.run_until_idle("test-worker")

    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT slot_start FROM schedule WHERE request_id = %s AND is_active", (request_id,)
        )
        slots = [row[0].astimezone(TZ) for row in cursor.fetchall()]
    db_conn.commit()
    assert all(time(6) <= slot.time() < time(22) for slot in slots), slots
    if not time(21, 45) <= horizon_start.time() < time(22):
        assert slots, "trạm mở trong horizon nên request phải có slot"


def test_verify_is_refused_with_409_and_station_stays_pending_when_the_cluster_snapshot_breaks(
    db_conn, real_llf
):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)  # cụm mới, chưa có biểu giá: snapshot không dựng được
        station_id, _port_id = add_station_with_port(cursor, cluster_id)
        set_hours(cursor, station_id, "06:00", "22:00", status="PENDING")
    db_conn.commit()
    as_admin()

    response = CLIENT.patch(f"/api/v1/admin/stations/{station_id}/verify", json={"verified": True})

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "STATION_SNAPSHOT_INVALID"
    assert detail["message"]
    assert detail["details"]["station_id"] == station_id
    assert real_llf == []
    pending = CLIENT.get("/api/v1/admin/stations", params={"status": "PENDING"}).json()["data"]
    assert [(row["station_id"], row["verified"]) for row in pending] == [(station_id, False)]


def as_user(user_id):
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", f"u{user_id}@sharegrid.vn", "Người dùng")


def test_unverifying_a_station_fails_its_booked_requests_and_notifies_each_owner_once(db_conn, real_llf):
    from backend.ai_contract import optimization_horizon

    horizon_start, horizon_end = optimization_horizon()
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        other_station, _ = add_station_with_port(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        booked = []
        for offset, status in ((0, "SCHEDULED"), (1, "CONFIRMED")):
            user_id, request_id = add_request(
                cursor, cluster_id, station_id, arrival=horizon_start + timedelta(minutes=offset),
                departure=horizon_end, energy_kwh=3, status=status,
            )
            add_slots(cursor, request_id, port_id, horizon_start + timedelta(hours=1 + offset), 2)
            booked.append((user_id, request_id))
        done_user, _done_request = add_request(
            cursor, cluster_id, station_id, arrival=horizon_start - timedelta(hours=3),
            departure=horizon_start - timedelta(hours=1), status="DONE",
        )
        bystander, _ = add_request(
            cursor, cluster_id, other_station, arrival=horizon_start + timedelta(minutes=2),
            departure=horizon_end, energy_kwh=3, status="SCHEDULED",
        )
    db_conn.commit()
    as_admin()

    response = CLIENT.patch(f"/api/v1/admin/stations/{station_id}/verify", json={"verified": False})

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "PENDING"
    assert response.json()["affected_request_ids"] == sorted(request_id for _, request_id in booked)
    for user_id, request_id in booked:
        as_user(user_id)
        inbox = CLIENT.get("/api/v1/notifications").json()["notifications"]
        assert [(item["request_id"], item["type"]) for item in inbox] == [(request_id, "STATION_UNAVAILABLE")]
        assert "ShareGrid Bạch Đằng" in inbox[0]["body"]
        assert "ngừng nhận" in inbox[0]["body"]
        mine = CLIENT.get("/api/v1/requests/me").json()["data"]
        assert [(row["request_id"], row["status"]) for row in mine] == [(request_id, "FAILED")]
        schedule = CLIENT.get(f"/api/v1/requests/{request_id}/schedule")
        assert schedule.status_code == 200, schedule.text
        assert schedule.json()["slots"] == []
    as_user(done_user)
    assert CLIENT.get("/api/v1/notifications").json()["notifications"] == []
    as_user(bystander)
    assert all(item["type"] != "STATION_UNAVAILABLE" for item in CLIENT.get("/api/v1/notifications").json()["notifications"])


# --- Seed demo: trạm giờ hành chính 06:00–22:00 đã duyệt sẵn -------------------------------


def _office_hours_demo_stations(db_conn):
    with db_conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT station_id, cluster_id, status, verified
            FROM charging_station
            WHERE source_type = 'SIMULATED' AND NOT is_24h
              AND open_time = '06:00' AND close_time = '22:00'
            ORDER BY station_id
            """
        )
        rows = cursor.fetchall()
    db_conn.rollback()
    return rows


def _office_hours_window():
    """Tối đa 3 giờ trong cửa sổ 06:00–22:00 gần nhất, trong horizon 24 giờ (ticket 13 từ
    chối khung ra ngoài giờ mở cửa hoặc dài hơn max_session_minutes = 360).

    Snapshot mang mọi cửa sổ mở cửa trong horizon (``_station_intervals``, EV-N01); test
    chọn cửa sổ đang mở hoặc mở kế tiếp. Khung đặt phải nằm trong cửa sổ đó, ở mọi
    giờ chạy test: trạm đang mở → từ slot kế tiếp (slot hiện tại có thể bị đóng băng) tới
    22:00 hôm nay; trạm đóng → 06:00 lần mở kế tiếp. Trả thêm ``expect_slots`` = False chỉ
    khi slot hiện tại là slot cuối trước 22:00: cửa sổ gần nhất không còn slot xếp được.
    """
    from backend.ai_contract import optimization_horizon

    slot0, _ = optimization_horizon()
    arrival = slot0 + timedelta(minutes=15)
    closing = datetime.combine(slot0.date(), time(22), TZ)
    if time(6) <= slot0.time() < time(22):
        if arrival < closing:
            return arrival, min(arrival + timedelta(hours=3), closing), True
        return slot0, closing, False
    day = slot0.date() + timedelta(days=1 if slot0.time() >= time(22) else 0)
    arrival = datetime.combine(day, time(6), TZ)
    return arrival, arrival + timedelta(hours=3), True


def _book(user_id, vehicle_id, station_id, key, window):
    arrival, departure, _expect_slots = window
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "user1@sharegrid.vn", "Khách")
    return CLIENT.post("/api/v1/requests", json={
        "user_id": user_id,
        "vehicle_id": vehicle_id,
        "station_id": station_id,
        "arrival_time": arrival.isoformat(),
        "departure_time": departure.isoformat(),
        "soc_now": 20,
        "soc_target": 80,
        "idempotency_key": key,
    })


def test_demo_seed_office_hours_stations_are_active_and_bookings_stay_inside_06_22(
    seeded_db, db_conn, real_llf
):
    offices = _office_hours_demo_stations(db_conn)
    assert len(offices) >= 2
    assert all(status == "ACTIVE" and verified for _, _, status, verified in offices)
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT u.user_id, v.vehicle_id FROM app_user u JOIN vehicle v ON v.user_id = u.user_id "
            "JOIN vehicle_model vm ON vm.model_id = v.model_id "
            "WHERE u.email = 'user1@sharegrid.vn' AND vm.connector_type = 'CCS2' ORDER BY v.vehicle_id LIMIT 1"
        )
        user_id, vehicle_id = cursor.fetchone()
        vehicles = []
        for index in range(len(offices)):  # mỗi lượt đặt một xe để không trùng giờ
            cursor.execute(
                "INSERT INTO vehicle (user_id, model_id, plate_number) "
                "SELECT user_id, model_id, %s FROM vehicle WHERE vehicle_id = %s RETURNING vehicle_id",
                (f"43A-777.{index:02d}", vehicle_id),
            )
            vehicles.append(cursor.fetchone()[0])
        cursor.execute(
            """
            SELECT DISTINCT s.station_id
            FROM charging_station s JOIN port p ON p.station_id = s.station_id
            WHERE s.station_id = ANY(%s) AND p.connector_type = 'CCS2' AND p.status = 'ACTIVE'
            ORDER BY s.station_id
            """,
            ([station_id for station_id, *_ in offices],),
        )
        ccs2_office = [row[0] for row in cursor.fetchall()]
    db_conn.commit()
    assert ccs2_office, "cần ít nhất một trạm 06–22 demo có cổng CCS2 cho ô tô trong catalog"

    for index, (station_id, _cluster_id, _, _) in enumerate(offices):
        # Đặt ở chính trạm (nếu xe cắm được) hoặc ở trạm khác cùng cụm: cụm không còn 502.
        target = station_id if station_id in ccs2_office else _other_ccs2_station(db_conn, station_id)
        window = _office_hours_window()
        response = _book(user_id, vehicles[index], target, f"office-hours-{index}", window)
        assert response.status_code == 202, response.text
        worker.run_until_idle("test-worker")

        if target == station_id:
            schedule = CLIENT.get(f"/api/v1/requests/{response.json()['request_id']}/schedule").json()
            starts = [datetime.fromisoformat(slot["slot_start"]).astimezone(TZ) for slot in schedule["slots"]]
            if window[2]:
                assert starts, "khung trong cửa sổ mở cửa gần nhất nên phải có slot"
            assert all(time(6) <= start.time() < time(22) for start in starts), starts


def _other_ccs2_station(db_conn, station_id):
    with db_conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT s.station_id
            FROM charging_station s
            JOIN charging_station office ON office.station_id = %s AND office.cluster_id = s.cluster_id
            JOIN port p ON p.station_id = s.station_id
            WHERE s.status = 'ACTIVE' AND s.station_id <> office.station_id
              AND p.connector_type = 'CCS2' AND p.status = 'ACTIVE'
            ORDER BY s.station_id LIMIT 1
            """,
            (station_id,),
        )
        row = cursor.fetchone()
    db_conn.rollback()
    assert row is not None
    return row[0]
