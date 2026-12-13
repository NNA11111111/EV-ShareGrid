"""HOST quản lý trạm/cổng trên PostgreSQL thật (EV-T01a, EV-T01b).

Chạy qua scripts/test.sh; không có TEST_DATABASE_URL thì bị bỏ qua.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend import ai_contract, worker
from backend.ai_contract import OptimizeResponse
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app


client = TestClient(app)


@pytest.fixture
def host_db(pg_database_url, db_conn, monkeypatch):
    """DB sạch có một cụm ACTIVE và một HOST đăng nhập; trả (db_conn, ids)."""
    close_pool()
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO grid_cluster (name, province, grid_limit_kw) "
            "VALUES ('Hải Châu – Trung tâm', 'Đà Nẵng', 500) RETURNING cluster_id"
        )
        cluster_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO app_user (role, full_name, email) "
            "VALUES ('HOST', 'Chủ trạm', 'host-db@sharegrid.vn') RETURNING user_id"
        )
        host_id = cursor.fetchone()[0]
    db_conn.commit()
    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        lambda: AuthUser(host_id, "HOST", "host-db@sharegrid.vn", "Chủ trạm"),
    )
    yield db_conn, {"cluster_id": cluster_id, "host_id": host_id}
    close_pool()


def _station_payload(cluster_id: int, n: int, *, with_location: bool = True) -> dict:
    payload = {
        "cluster_id": cluster_id,
        "name": f"ShareGrid thử {n}",
        "address": f"{n} Bạch Đằng, Hải Châu",
        "province": "Đà Nẵng",
        "station_power_kw": 22,
    }
    if with_location:
        payload |= {"lat": 16.06 + n / 1000, "lng": 108.22 + n / 1000}
    return payload


def test_host_creates_five_stations_in_a_row(host_db):
    _, ids = host_db

    responses = [
        client.post(
            "/api/v1/host/stations",
            json=_station_payload(ids["cluster_id"], n, with_location=n % 2 == 0),
        )
        for n in range(5)
    ]

    assert [r.status_code for r in responses] == [201] * 5, [r.text for r in responses]
    assert all(r.json()["status"] == "PENDING" for r in responses)
    assert all(r.json()["verified"] is False for r in responses)
    assert len({r.json()["station_id"] for r in responses}) == 5

    listed = client.get("/api/v1/host/stations").json()
    assert listed["count"] == 5
    first = listed["data"][0]
    assert float(first["lat"]) == pytest.approx(16.06)
    assert float(first["lng"]) == pytest.approx(108.22)

    with db_conn_cursor(host_db) as cursor:
        cursor.execute(
            "SELECT ST_X(location), ST_Y(location) FROM charging_station WHERE station_id = %s",
            (first["station_id"],),
        )
        assert cursor.fetchone() == pytest.approx((108.22, 16.06))


def test_host_station_list_carries_every_editable_field(host_db):
    """Form sửa trạm (ticket 31) điền sẵn từ danh sách: giờ, 24h, loại xe, phí, max_session."""
    _, ids = host_db
    payload = _station_payload(ids["cluster_id"], 7) | {
        "is_24h": False, "open_time": "06:00", "close_time": "22:30",
        "supported_vehicle_type": "CAR", "service_fee_vnd": 15000, "area_label": "Ven sông",
    }
    created = client.post("/api/v1/host/stations", json=payload)
    assert created.status_code == 201, created.text

    station = client.get("/api/v1/host/stations").json()["data"][0]

    assert station["open_time"] == "06:00"
    assert station["close_time"] == "22:30"
    assert station["is_24h"] is False
    assert station["supported_vehicle_type"] == "CAR"
    assert float(station["service_fee_vnd"]) == 15000
    assert station["province"] == "Đà Nẵng"
    assert station["area_label"] == "Ven sông"
    assert station["max_session_minutes"] == 360
    assert station["expected_back_at"] is None


def db_conn_cursor(host_db):
    return host_db[0].cursor()


@pytest.fixture
def ai_snapshots(monkeypatch):
    """Thay AI Engine (ranh giới HTTP ngoài) bằng bản ghi snapshot, trả lịch rỗng OPTIMAL."""
    snapshots: list[dict] = []

    def fake_call_ai(snapshot):
        snapshots.append(dict(snapshot))
        return OptimizeResponse.model_validate({
            "status": "OPTIMAL",
            "algorithm": "MILP_MPC",
            "solve_ms": 1,
            "kpi": {
                "total_shortfall_kwh": 0, "total_cost_vnd": 0, "peak_power_kw": 0,
                "on_time_rate": 1, "cap_violations": 0,
            },
            "request_results": [],
            "schedules": [],
        })

    monkeypatch.setattr(ai_contract, "_call_ai", fake_call_ai)
    return snapshots


def _approve_station(db_conn, cluster_id: int, station_id: int) -> None:
    """Giả lập ADMIN duyệt trạm và cấu hình biểu giá phủ 24 h để cụm giải được."""
    with db_conn.cursor() as cursor:
        cursor.execute(
            "UPDATE charging_station SET status = 'ACTIVE', verified = TRUE WHERE station_id = %s",
            (station_id,),
        )
        for day_type in ("MON_SAT", "SUNDAY"):
            cursor.execute(
                "INSERT INTO tariff_window (cluster_id, day_type, band, start_time, end_time, "
                "price_vnd_kwh, valid_from, valid_to) "
                "VALUES (%s, %s, 'NORMAL', '00:00', '00:00', 2700, '2026-01-01', '2099-12-31')",
                (cluster_id, day_type),
            )
    db_conn.commit()


def _snapshot_port(snapshot: dict, port_id: int) -> dict:
    return next(
        port
        for station in snapshot["stations"]
        for port in station["ports"]
        if str(port["port_id"]) == str(port_id)
    )


def test_host_reactivates_port_and_cluster_is_reoptimized(host_db, ai_snapshots):
    db_conn, ids = host_db
    station = client.post("/api/v1/host/stations", json=_station_payload(ids["cluster_id"], 1))
    station_id = station.json()["station_id"]
    port = client.post(
        f"/api/v1/host/stations/{station_id}/ports",
        json={"port_code": "P1", "connector_type": "CCS2", "control_type": "CONTINUOUS",
              "min_power_kw": 0, "max_power_kw": 11},
    )
    assert port.status_code == 201, port.text
    port_id = port.json()["port_id"]
    _approve_station(db_conn, ids["cluster_id"], station_id)

    down = client.patch(f"/api/v1/host/ports/{port_id}/status", json={"status": "OFFLINE"})
    assert down.status_code == 200, down.text
    assert ai_snapshots == []  # route chỉ xếp job; worker gọi AI
    worker.run_until_idle("test-worker")
    assert _snapshot_port(ai_snapshots[-1], port_id)["status"] == "OFFLINE"

    up = client.patch(f"/api/v1/host/ports/{port_id}/status", json={"status": "ACTIVE"})
    worker.run_until_idle("test-worker")

    assert up.status_code == 200, up.text
    assert up.json()["status"] == "ACTIVE"
    assert up.json()["reoptimize"]["status"] == "QUEUED"
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT status FROM optimization_job WHERE job_id = %s", (up.json()["job_id"],))
        assert cursor.fetchone() == ("COMPLETED",)
    db_conn.commit()
    assert len(ai_snapshots) == 2
    assert _snapshot_port(ai_snapshots[-1], port_id)["status"] == "ACTIVE"
    ports = client.get("/api/v1/host/stations").json()["data"][0]["ports"]
    assert [(p["port_id"], p["status"]) for p in ports] == [(port_id, "ACTIVE")]


def _approved_port(host_db) -> int:
    db_conn, ids = host_db
    station_id = client.post(
        "/api/v1/host/stations", json=_station_payload(ids["cluster_id"], 1)
    ).json()["station_id"]
    port_id = client.post(
        f"/api/v1/host/stations/{station_id}/ports",
        json={"port_code": "P1", "connector_type": "Type2", "control_type": "CONTINUOUS",
              "max_power_kw": 7},
    ).json()["port_id"]
    _approve_station(db_conn, ids["cluster_id"], station_id)
    return port_id


def test_maintenance_records_expected_back_time_until_port_is_reactivated(host_db, ai_snapshots):
    port_id = _approved_port(host_db)
    back_at = (datetime.now(timezone.utc) + timedelta(hours=3)).replace(microsecond=0)

    down = client.patch(
        f"/api/v1/host/ports/{port_id}/status",
        json={"status": "MAINTENANCE", "expected_back_at": back_at.isoformat()},
    )

    assert down.status_code == 200, down.text
    assert down.json()["status"] == "MAINTENANCE"
    assert datetime.fromisoformat(down.json()["expected_back_at"]) == back_at
    assert down.json()["expected_back_at"].endswith("+07:00")
    listed = client.get("/api/v1/host/stations").json()["data"][0]["ports"][0]
    assert datetime.fromisoformat(listed["expected_back_at"]) == back_at
    worker.run_until_idle("test-worker")
    assert _snapshot_port(ai_snapshots[-1], port_id)["status"] == "MAINTENANCE"

    up = client.patch(f"/api/v1/host/ports/{port_id}/status", json={"status": "ACTIVE"})

    assert up.status_code == 200, up.text
    assert up.json()["expected_back_at"] is None
    listed = client.get("/api/v1/host/stations").json()["data"][0]["ports"][0]
    assert listed["expected_back_at"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"status": "ACTIVE", "expected_back_at": "2099-01-01T08:00:00+07:00"},
        {"status": "MAINTENANCE", "expected_back_at": "2020-01-01T08:00:00+07:00"},
        {"status": "OFFLINE", "expected_back_at": "2099-01-01T08:00:00"},
    ],
    ids=["active-with-eta", "eta-in-past", "eta-without-offset"],
)
def test_invalid_expected_back_time_is_rejected_without_reoptimizing(host_db, ai_snapshots, body):
    port_id = _approved_port(host_db)

    response = client.patch(f"/api/v1/host/ports/{port_id}/status", json=body)

    assert response.status_code == 422, response.text
    assert ai_snapshots == []
    port = client.get("/api/v1/host/stations").json()["data"][0]["ports"][0]
    assert port["status"] == "ACTIVE"
