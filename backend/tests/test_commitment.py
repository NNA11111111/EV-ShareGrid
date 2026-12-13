"""Ticket 16 / EV-N06: cam kết năng lượng khi xác nhận lịch, chạy trên PostgreSQL thật.

Cam kết = kWh lịch hiện hành cấp được cho cả phiên (``energy_needed − shortfall``), hiệu lực
tới ``commit_until = departure_time``. AI báo ``commitment_met = false`` ở lượt làm cam kết
bị phá → một notification khẩn ``COMMITMENT_BROKEN`` thay cho thông báo đổi lịch thường.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from ai_engine.schemas import OptimizeResponse
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.tests.test_tariff_book import add_cluster, add_request, add_slots, add_station_with_port, add_tariffs


TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CLIENT = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


def as_user(user_id):
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id, "USER", "u@sharegrid.vn", "U")


def test_confirm_promises_the_energy_the_current_schedule_delivers_until_departure(db_conn):
    # Cần 12 kWh, lịch hiện hành thiếu 3,25 kWh → hứa 8,75 kWh cho cả phiên, tới giờ rời 22:00.
    arrival = datetime(2026, 12, 20, 19, 0, tzinfo=TZ)
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=arrival, departure=arrival + timedelta(hours=3),
            energy_kwh=12, shortfall_kwh=3.25,
        )
        add_slots(cursor, request_id, port_id, datetime(2026, 12, 20, 20, 0, tzinfo=TZ), 4)
        add_slots(cursor, request_id, port_id, datetime(2026, 12, 20, 21, 30, tzinfo=TZ), 2)
    db_conn.commit()
    as_user(user_id)

    response = CLIENT.post(f"/api/v1/requests/{request_id}/confirm")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "request_id": request_id,
        "status": "CONFIRMED",
        "committed_kwh": 8.75,
        "commit_until": "2026-12-20T22:00:00+07:00",
    }
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT status, committed_kwh, commit_until FROM charging_request WHERE request_id = %s",
            (request_id,),
        )
        status, committed_kwh, commit_until = cursor.fetchone()
    db_conn.commit()
    assert status == "CONFIRMED"
    assert float(committed_kwh) == 8.75
    assert commit_until == datetime(2026, 12, 20, 22, 0, tzinfo=TZ)

    # Xác nhận lại không đổi cam kết đang có, kể cả khi lịch đã khác.
    with db_conn.cursor() as cursor:
        cursor.execute("UPDATE charging_request SET shortfall_kwh = 6 WHERE request_id = %s", (request_id,))
    db_conn.commit()
    again = CLIENT.post(f"/api/v1/requests/{request_id}/confirm")
    assert again.status_code == 200, again.text
    assert again.json()["committed_kwh"] == 8.75


@pytest.fixture
def confirmed(db_conn):
    """Request đã xác nhận trong horizon: lịch 4 slot 7 kW từ slot hiện tại, hứa 7 kWh."""
    from backend.ai_contract import optimization_horizon

    slot0, _ = optimization_horizon()
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=slot0, departure=slot0 + timedelta(hours=3),
            energy_kwh=7,
        )
        add_slots(cursor, request_id, port_id, slot0, 4)
    db_conn.commit()
    as_user(user_id)
    response = CLIENT.post(f"/api/v1/requests/{request_id}/confirm")
    assert response.status_code == 200, response.text
    assert response.json()["committed_kwh"] == 7.0
    return {"cluster_id": cluster_id, "port_id": port_id, "user_id": user_id,
            "request_id": request_id, "slot0": slot0}


def plan(confirmed, count, start=0):
    """Slot (request, cổng, giờ, 7 kW) cho AI giả, từ slot ``start`` sau slot hiện tại."""
    return [
        (confirmed["request_id"], confirmed["port_id"],
         confirmed["slot0"] + timedelta(minutes=15 * (start + index)), 7)
        for index in range(count)
    ]


def test_snapshot_carries_the_commitment_of_a_confirmed_request(confirmed):
    from backend.reoptimize import reoptimize_cluster
    from backend.tests.test_reoptimize import ai_answer

    seen = []

    def ai(snapshot):
        seen.append(snapshot)
        return ai_answer(snapshot, plan(confirmed, 4))

    outcome = reoptimize_cluster(confirmed["cluster_id"], solve=ai)

    assert outcome.status == "COMPLETED", outcome
    (request,) = seen[0]["requests"]
    assert request["committed_kwh"] == 7.0
    until = confirmed["slot0"] + timedelta(hours=3)
    assert request["commit_until"] == until.astimezone(TZ).isoformat()


def notifications(db_conn, user_id):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT type, title, body FROM notification WHERE user_id = %s ORDER BY notif_id",
            (user_id,),
        )
        rows = cursor.fetchall()
    db_conn.commit()
    return rows


BROKEN_EXPLANATION = "Thiếu 3,50 kWh so với 7,00 kWh đã cam kết vì cổng P1 chuyển sang bảo trì."


def broken_answer(snapshot, slots):
    """AI giả báo cam kết bị phá: chỉ cấp 3,5 kWh, thiếu 3,5 kWh so với 7 kWh đã hứa."""
    from backend.tests.test_reoptimize import ai_answer

    answer = ai_answer(snapshot, slots).model_dump(mode="json")
    for result in answer["request_results"]:
        result.update(allocated_kwh=3.5, shortfall_kwh=3.5, commitment_met=False,
                      explanation=BROKEN_EXPLANATION)
    return OptimizeResponse.model_validate(answer)


def test_a_run_that_cuts_energy_below_the_commitment_sends_one_urgent_notification(db_conn, confirmed):
    from backend.reoptimize import reoptimize_cluster

    # Hứa 7 kWh; lượt mới chỉ còn 2 slot 7 kW = 3,5 kWh, AI báo commitment_met = false.
    cut = reoptimize_cluster(confirmed["cluster_id"], solve=lambda s: broken_answer(s, plan(confirmed, 2)))
    again = reoptimize_cluster(confirmed["cluster_id"], solve=lambda s: broken_answer(s, plan(confirmed, 2)))

    assert cut.status == again.status == "COMPLETED"
    kinds = [row[0] for row in notifications(db_conn, confirmed["user_id"])]
    assert kinds.count("COMMITMENT_BROKEN") == 1  # lượt sau vẫn thiếu như cũ → không báo lại
    assert "SCHEDULE_CHANGED" not in kinds  # báo khẩn thay cho thông báo đổi lịch thường
    broken = [row for row in notifications(db_conn, confirmed["user_id"]) if row[0] == "COMMITMENT_BROKEN"]
    _, title, body = broken[0]
    assert title.startswith("Khẩn")
    assert body.startswith(BROKEN_EXPLANATION)


def test_a_run_that_keeps_the_promised_energy_sends_no_urgent_notification(db_conn, confirmed):
    from backend.reoptimize import reoptimize_cluster
    from backend.tests.test_reoptimize import ai_answer

    # Dời sang slot khác nhưng vẫn đủ 7 kWh trước hạn cam kết.
    outcome = reoptimize_cluster(confirmed["cluster_id"], solve=lambda s: ai_answer(s, plan(confirmed, 4, start=2)))

    assert outcome.status == "COMPLETED"
    assert [row[0] for row in notifications(db_conn, confirmed["user_id"])] == ["SCHEDULE_CHANGED"]


def test_schedule_response_shows_the_commitment(confirmed):
    response = CLIENT.get(f"/api/v1/requests/{confirmed['request_id']}/schedule")

    assert response.status_code == 200, response.text
    until = confirmed["slot0"] + timedelta(hours=3)
    assert response.json()["committed_kwh"] == 7.0
    assert response.json()["commit_until"] == until.astimezone(TZ).isoformat()
