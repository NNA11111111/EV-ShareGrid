"""Ticket 17 (EV-T12a): CRUD cụm/trạm cho ADMIN/HOST và nhật ký audit_log.

Mỗi thao tác ADMIN/HOST làm đổi dữ liệu ghi đúng một dòng audit (ai, khi nào, đối tượng,
cũ → mới), đọc lại qua ``GET /api/v1/admin/audit-logs``. Chạy trên PostgreSQL thật.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.tests.test_seed_constraints import catalog_frames, seeded_db  # noqa: F401 (fixture)
from backend.tests.test_tariff_book import (
    add_cluster, add_request, add_slots, add_station_with_port, add_tariffs, evn_payload,
)


CLIENT = TestClient(app)
ADMIN = AuthUser(9001, "ADMIN", "admin@sharegrid.vn", "Quản trị viên")


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


def act_as(user: AuthUser) -> None:
    app.dependency_overrides[get_current_user] = lambda: user


def audit_entries(**params) -> list[dict]:
    """Nhật ký theo góc nhìn ADMIN (mới nhất trước)."""
    current = app.dependency_overrides.get(get_current_user)
    act_as(ADMIN)
    try:
        response = CLIENT.get("/api/v1/admin/audit-logs", params=params)
    finally:
        if current is not None:
            app.dependency_overrides[get_current_user] = current
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_admin_creates_a_cluster_and_the_audit_log_records_who_and_what(db_conn):
    act_as(ADMIN)

    response = CLIENT.post(
        "/api/v1/admin/clusters",
        json={"name": "Cụm Liên Chiểu", "province": "Đà Nẵng", "grid_limit_kw": 300},
    )

    assert response.status_code == 201, response.text
    created = response.json()
    assert created["name"] == "Cụm Liên Chiểu"
    assert created["status"] == "ACTIVE"
    assert created["grid_limit_kw"] == 300
    [entry] = audit_entries()
    assert entry["actor_user_id"] == ADMIN.user_id
    assert entry["actor_role"] == "ADMIN"
    assert entry["action"] == "CLUSTER_CREATED"
    assert entry["entity_type"] == "grid_cluster"
    assert entry["entity_id"] == created["cluster_id"]
    assert entry["old_value"] is None
    assert entry["new_value"]["name"] == "Cụm Liên Chiểu"
    assert entry["new_value"]["grid_limit_kw"] == 300
    assert entry["created_at"].endswith("+07:00")


def test_a_cluster_created_after_the_catalog_seed_gets_a_fresh_id_and_seed_clusters_are_untouched(
    seeded_db, db_conn
):
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT cluster_id, name, grid_limit_kw FROM grid_cluster ORDER BY cluster_id")
        seed_before = cursor.fetchall()
    db_conn.rollback()
    last_seed_id = max(row[0] for row in seed_before)
    act_as(ADMIN)

    response = CLIENT.post(
        "/api/v1/admin/clusters",
        json={"name": "Cụm Ngũ Hành Sơn", "province": "Đà Nẵng", "grid_limit_kw": 250},
    )

    assert response.status_code == 201, response.text
    assert response.json()["cluster_id"] > last_seed_id
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT cluster_id, name, grid_limit_kw FROM grid_cluster WHERE cluster_id <= %s ORDER BY cluster_id",
            (last_seed_id,),
        )
        assert cursor.fetchall() == seed_before
    db_conn.rollback()
    duplicate = CLIENT.post(
        "/api/v1/admin/clusters",
        json={"name": "cụm ngũ hành sơn", "province": "Đà Nẵng", "grid_limit_kw": 250},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "CLUSTER_NAME_TAKEN"
    assert [entry["action"] for entry in audit_entries()] == ["CLUSTER_CREATED"]


def queued_jobs(db_conn, cluster_id) -> list[tuple]:
    with db_conn.cursor() as cursor:
        cursor.execute(
            "SELECT job_id, trigger_type FROM optimization_job WHERE cluster_id = %s AND status = 'QUEUED'",
            (cluster_id,),
        )
        rows = cursor.fetchall()
    db_conn.rollback()
    return rows


def test_admin_patches_several_cluster_fields_and_the_audit_keeps_only_old_and_new_of_changed_ones(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
    db_conn.commit()
    act_as(ADMIN)

    response = CLIENT.patch(
        f"/api/v1/admin/clusters/{cluster_id}",
        json={"name": "Hải Châu mở rộng", "grid_limit_kw": 420, "province": "Đà Nẵng"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["name"], body["grid_limit_kw"], body["status"]) == ("Hải Châu mở rộng", 420, "ACTIVE")
    assert body["reoptimize"]["status"] == "QUEUED"
    assert queued_jobs(db_conn, cluster_id) == [(body["job_id"], "GRID_LIMIT_CHANGED")]
    [entry] = audit_entries(entity_type="grid_cluster", entity_id=cluster_id)
    assert entry["action"] == "CLUSTER_UPDATED"
    assert entry["old_value"] == {"name": "Hải Châu – Trung tâm", "grid_limit_kw": 500}
    assert entry["new_value"] == {"name": "Hải Châu mở rộng", "grid_limit_kw": 420}


def test_renaming_a_cluster_does_not_reoptimize_and_an_unknown_cluster_is_404(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
    db_conn.commit()
    act_as(ADMIN)

    renamed = CLIENT.patch(f"/api/v1/admin/clusters/{cluster_id}", json={"name": "Cụm A"})
    missing = CLIENT.patch("/api/v1/admin/clusters/999999", json={"name": "Cụm B"})
    empty = CLIENT.patch(f"/api/v1/admin/clusters/{cluster_id}", json={})

    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["job_id"] is None
    assert queued_jobs(db_conn, cluster_id) == []
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "CLUSTER_NOT_FOUND"
    assert empty.status_code == 422
    assert [entry["action"] for entry in audit_entries()] == ["CLUSTER_UPDATED"]


def test_a_cluster_with_active_stations_cannot_be_deactivated(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        station_id, _ = add_station_with_port(cursor, cluster_id)
        empty_cluster = add_cluster(cursor, "Cụm trống")
    db_conn.commit()
    act_as(ADMIN)

    refused = CLIENT.patch(f"/api/v1/admin/clusters/{cluster_id}", json={"status": "INACTIVE"})
    allowed = CLIENT.patch(f"/api/v1/admin/clusters/{empty_cluster}", json={"status": "INACTIVE"})

    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "CLUSTER_IN_USE"
    assert refused.json()["detail"]["details"]["active_station_ids"] == [station_id]
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["status"] == "INACTIVE"
    [entry] = audit_entries()
    assert (entry["entity_id"], entry["old_value"], entry["new_value"]) == (
        empty_cluster, {"status": "ACTIVE"}, {"status": "INACTIVE"},
    )


# --- Kiểm duyệt trạm ----------------------------------------------------------------------


def add_host(cursor, email="chu-tram@sharegrid.vn") -> AuthUser:
    cursor.execute(
        "INSERT INTO app_user (role, full_name, email) VALUES ('HOST', 'Chủ trạm', %s) RETURNING user_id",
        (email,),
    )
    return AuthUser(cursor.fetchone()[0], "HOST", email, "Chủ trạm")


def own_station(cursor, station_id, host: AuthUser, *, status=None) -> None:
    cursor.execute("UPDATE charging_station SET owner_id = %s WHERE station_id = %s", (host.user_id, station_id))
    if status is not None:
        cursor.execute(
            "UPDATE charging_station SET status = %s, verified = %s WHERE station_id = %s",
            (status, status == "ACTIVE", station_id),
        )


def inbox(user: AuthUser) -> list[dict]:
    act_as(user)
    response = CLIENT.get("/api/v1/notifications")
    assert response.status_code == 200, response.text
    return response.json()["notifications"]


def test_rejecting_a_pending_station_marks_it_rejected_and_tells_the_host_why(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        host = add_host(cursor)
        station_id, _ = add_station_with_port(cursor, cluster_id)
        own_station(cursor, station_id, host, status="PENDING")
        active_id, _ = add_station_with_port(cursor, cluster_id)
    db_conn.commit()
    act_as(ADMIN)

    response = CLIENT.patch(
        f"/api/v1/admin/stations/{station_id}/reject", json={"reason": "Công suất trạm ghi nhầm tổng cổng"},
    )
    not_pending = CLIENT.patch(f"/api/v1/admin/stations/{active_id}/reject", json={"reason": "Thử từ chối"})

    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["verified"]) == ("REJECTED", False)
    assert not_pending.status_code == 409
    assert not_pending.json()["detail"]["code"] == "STATION_NOT_PENDING"
    [notice] = inbox(host)
    assert notice["type"] == "STATION_REJECTED"
    assert notice["request_id"] is None
    assert "Công suất trạm ghi nhầm tổng cổng" in notice["body"]
    [entry] = audit_entries()
    assert (entry["action"], entry["entity_type"], entry["entity_id"]) == (
        "STATION_REJECTED", "charging_station", station_id,
    )
    assert entry["old_value"] == {"status": "PENDING"}
    assert entry["new_value"] == {"status": "REJECTED", "reason": "Công suất trạm ghi nhầm tổng cổng"}


def test_locking_an_active_station_fails_its_bookings_notifies_everyone_and_reoptimizes(db_conn):
    from backend.ai_contract import optimization_horizon

    horizon_start, horizon_end = optimization_horizon()
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        host = add_host(cursor)
        add_station_with_port(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        own_station(cursor, station_id, host)
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=horizon_start, departure=horizon_end,
            energy_kwh=3, status="SCHEDULED",
        )
        add_slots(cursor, request_id, port_id, horizon_start + timedelta(hours=1), 2)
    db_conn.commit()
    act_as(ADMIN)

    response = CLIENT.patch(f"/api/v1/admin/stations/{station_id}/lock", json={"reason": "Vi phạm an toàn PCCC"})
    again = CLIENT.patch(f"/api/v1/admin/stations/{station_id}/lock", json={"reason": "Lần hai"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["verified"], body["affected_request_ids"]) == ("LOCKED", False, [request_id])
    assert queued_jobs(db_conn, cluster_id) == [(body["job_id"], "STATION_LOCKED")]
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "STATION_ALREADY_LOCKED"
    [host_notice] = inbox(host)
    assert host_notice["type"] == "STATION_LOCKED"
    assert "Vi phạm an toàn PCCC" in host_notice["body"]
    driver = AuthUser(user_id, "USER", "u@sharegrid.vn", "Người dùng")
    assert [(item["request_id"], item["type"]) for item in inbox(driver)] == [(request_id, "STATION_UNAVAILABLE")]
    [entry] = audit_entries()
    assert entry["action"] == "STATION_LOCKED"
    assert entry["old_value"] == {"status": "ACTIVE", "verified": True}
    assert entry["new_value"] == {
        "status": "LOCKED", "verified": False, "reason": "Vi phạm an toàn PCCC",
        "affected_request_ids": [request_id],
    }


def test_verify_and_unverify_are_audited(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, _ = add_station_with_port(cursor, cluster_id)
        own_station(cursor, station_id, add_host(cursor), status="PENDING")
    db_conn.commit()
    act_as(ADMIN)

    approved = CLIENT.patch(f"/api/v1/admin/stations/{station_id}/verify", json={"verified": True})
    withdrawn = CLIENT.patch(f"/api/v1/admin/stations/{station_id}/verify", json={"verified": False})

    assert approved.status_code == 200, approved.text
    assert withdrawn.status_code == 200, withdrawn.text
    unverified, verified = audit_entries(entity_type="charging_station")
    assert all(entry["actor_user_id"] == ADMIN.user_id for entry in (unverified, verified))
    assert (verified["action"], verified["old_value"], verified["new_value"]) == (
        "STATION_VERIFIED", {"status": "PENDING", "verified": False}, {"status": "ACTIVE", "verified": True},
    )
    assert (unverified["action"], unverified["old_value"], unverified["new_value"]) == (
        "STATION_UNVERIFIED", {"status": "ACTIVE", "verified": True},
        {"status": "PENDING", "verified": False, "affected_request_ids": [], "stopped_request_ids": []},
    )


def test_replacing_cluster_tariffs_is_audited_with_the_previous_and_the_new_set(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
    db_conn.commit()
    act_as(ADMIN)

    response = CLIENT.put(f"/api/v1/admin/clusters/{cluster_id}/tariffs", json=evn_payload(scale=2))

    assert response.status_code == 200, response.text
    [entry] = audit_entries()
    assert (entry["action"], entry["entity_type"], entry["entity_id"]) == (
        "TARIFFS_REPLACED", "grid_cluster", cluster_id,
    )
    sunday_normal = {"day_type": "SUNDAY", "band": "NORMAL", "start_time": "06:00", "end_time": "24:00"}
    assert len(entry["old_value"]["tariffs"]) == len(entry["new_value"]["tariffs"]) == 6
    assert {**sunday_normal, "price_vnd_kwh": 2700} in entry["old_value"]["tariffs"]
    assert {**sunday_normal, "price_vnd_kwh": 5400} in entry["new_value"]["tariffs"]
    assert entry["new_value"]["valid_from"] == response.json()["valid_from"]


# --- HOST ---------------------------------------------------------------------------------


def test_host_station_port_and_port_status_changes_each_write_one_audit_row(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        host = add_host(cursor)
    db_conn.commit()
    act_as(host)

    station = CLIENT.post("/api/v1/host/stations", json={
        "cluster_id": cluster_id, "name": "Trạm nhà chị Lan", "address": "12 Lê Duẩn",
        "province": "Đà Nẵng", "station_power_kw": 11, "lat": 16.07, "lng": 108.21,
    })
    assert station.status_code == 201, station.text
    station_id = station.json()["station_id"]
    port = CLIENT.post(f"/api/v1/host/stations/{station_id}/ports", json={
        "port_code": "P1", "connector_type": "Type2", "control_type": "CONTINUOUS", "max_power_kw": 7,
    })
    assert port.status_code == 201, port.text
    port_id = port.json()["port_id"]
    status = CLIENT.patch(f"/api/v1/host/ports/{port_id}/status", json={"status": "MAINTENANCE"})
    assert status.status_code == 200, status.text

    port_status, port_created, station_created = audit_entries(actor_user_id=host.user_id)
    assert all(entry["actor_role"] == "HOST" for entry in (port_status, port_created, station_created))
    assert (station_created["action"], station_created["entity_id"]) == ("STATION_CREATED", station_id)
    assert station_created["old_value"] is None
    assert station_created["new_value"]["name"] == "Trạm nhà chị Lan"
    assert station_created["new_value"]["status"] == "PENDING"
    assert (port_created["action"], port_created["entity_type"], port_created["entity_id"]) == (
        "PORT_CREATED", "port", port_id,
    )
    assert port_created["new_value"]["port_code"] == "P1"
    assert port_created["new_value"]["station_id"] == station_id
    assert (port_status["action"], port_status["old_value"], port_status["new_value"]) == (
        "PORT_STATUS_CHANGED",
        {"status": "ACTIVE", "expected_back_at": None},
        {"status": "MAINTENANCE", "expected_back_at": None},
    )


def test_host_edits_own_active_station_and_scheduling_fields_reoptimize_the_cluster(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        host = add_host(cursor)
        other_host = add_host(cursor, "chu-tram-khac@sharegrid.vn")
        station_id, _ = add_station_with_port(cursor, cluster_id)
        own_station(cursor, station_id, host)
    db_conn.commit()

    act_as(other_host)
    foreign = CLIENT.patch(f"/api/v1/host/stations/{station_id}", json={"name": "Chiếm trạm"})
    act_as(host)
    edited = CLIENT.patch(
        f"/api/v1/host/stations/{station_id}",
        json={"name": "ShareGrid Bạch Đằng 2", "station_power_kw": 15, "service_fee_vnd": 5000},
    )

    assert foreign.status_code == 404
    assert edited.status_code == 200, edited.text
    body = edited.json()
    assert (body["name"], body["station_power_kw"], body["status"]) == ("ShareGrid Bạch Đằng 2", 15, "ACTIVE")
    assert queued_jobs(db_conn, cluster_id) == [(body["job_id"], "STATION_UPDATED")]
    [entry] = audit_entries()
    assert (entry["action"], entry["actor_user_id"], entry["entity_id"]) == (
        "STATION_UPDATED", host.user_id, station_id,
    )
    assert entry["old_value"] == {"name": "ShareGrid Bạch Đằng", "station_power_kw": 22, "service_fee_vnd": 0}
    assert entry["new_value"] == {"name": "ShareGrid Bạch Đằng 2", "station_power_kw": 15, "service_fee_vnd": 5000}


def test_raising_the_power_of_an_approved_station_needs_the_admin(db_conn):
    """CLAUDE.md §4.3.2: HOST hạ trần trạm đã duyệt được; tăng thì ADMIN duyệt lại (409)."""
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        host = add_host(cursor)
        station_id, _ = add_station_with_port(cursor, cluster_id)
        own_station(cursor, station_id, host)
    db_conn.commit()
    act_as(host)

    raised = CLIENT.patch(f"/api/v1/host/stations/{station_id}", json={"station_power_kw": 30})
    huge = CLIENT.patch(f"/api/v1/host/stations/{station_id}", json={"station_power_kw": 5000})

    assert raised.status_code == 409, raised.text
    assert raised.json()["detail"]["code"] == "STATION_POWER_INCREASE_NEEDS_ADMIN"
    assert raised.json()["detail"]["message"] == "Tăng công suất trạm cần quản trị viên duyệt lại"
    assert raised.json()["detail"]["details"] == {
        "station_id": station_id, "station_power_kw": 22, "requested_kw": 30,
    }
    assert huge.status_code == 422
    assert audit_entries() == []
    assert queued_jobs(db_conn, cluster_id) == []

    act_as(ADMIN)
    approved = CLIENT.patch(f"/api/v1/admin/stations/{station_id}", json={"station_power_kw": 30})

    assert approved.status_code == 200, approved.text
    assert approved.json()["station_power_kw"] == 30


def test_editing_a_rejected_station_resubmits_it_and_a_locked_station_cannot_be_edited(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        host = add_host(cursor)
        rejected_id, _ = add_station_with_port(cursor, cluster_id)
        own_station(cursor, rejected_id, host, status="REJECTED")
        locked_id, _ = add_station_with_port(cursor, cluster_id)
        own_station(cursor, locked_id, host, status="LOCKED")
    db_conn.commit()
    act_as(host)

    resubmitted = CLIENT.patch(f"/api/v1/host/stations/{rejected_id}", json={"station_power_kw": 11})
    locked = CLIENT.patch(f"/api/v1/host/stations/{locked_id}", json={"station_power_kw": 11})

    assert resubmitted.status_code == 200, resubmitted.text
    assert (resubmitted.json()["status"], resubmitted.json()["job_id"]) == ("PENDING", None)
    assert locked.status_code == 409
    assert locked.json()["detail"]["code"] == "STATION_LOCKED"
    [entry] = audit_entries()
    assert entry["old_value"] == {"status": "REJECTED", "station_power_kw": 22}
    assert entry["new_value"] == {"status": "PENDING", "station_power_kw": 11}


def test_host_puts_a_whole_station_into_maintenance_then_back_to_active(db_conn):
    from backend.ai_contract import optimization_horizon

    horizon_start, horizon_end = optimization_horizon()
    back_at = (horizon_start + timedelta(hours=6)).isoformat()
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        host = add_host(cursor)
        add_station_with_port(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        own_station(cursor, station_id, host)
        pending_id, _ = add_station_with_port(cursor, cluster_id)
        own_station(cursor, pending_id, host, status="PENDING")
        user_id, request_id = add_request(
            cursor, cluster_id, station_id, arrival=horizon_start, departure=horizon_end,
            energy_kwh=3, status="CONFIRMED",
        )
        add_slots(cursor, request_id, port_id, horizon_start + timedelta(hours=1), 2)
    db_conn.commit()
    act_as(host)

    down = CLIENT.patch(
        f"/api/v1/host/stations/{station_id}/status", json={"status": "MAINTENANCE", "expected_back_at": back_at},
    )
    assert down.status_code == 200, down.text
    assert (down.json()["status"], down.json()["affected_request_ids"]) == ("MAINTENANCE", [request_id])
    assert down.json()["expected_back_at"].endswith("+07:00")
    assert queued_jobs(db_conn, cluster_id) == [(down.json()["job_id"], "STATION_FAULT")]
    driver = AuthUser(user_id, "USER", "u@sharegrid.vn", "Người dùng")
    [notice] = inbox(driver)
    assert (notice["request_id"], notice["type"]) == (request_id, "STATION_UNAVAILABLE")
    assert "bảo trì" in notice["body"]
    act_as(host)

    up = CLIENT.patch(f"/api/v1/host/stations/{station_id}/status", json={"status": "ACTIVE"})
    not_approved = CLIENT.patch(f"/api/v1/host/stations/{pending_id}/status", json={"status": "MAINTENANCE"})

    assert up.status_code == 200, up.text
    assert (up.json()["status"], up.json()["expected_back_at"]) == ("ACTIVE", None)
    assert not_approved.status_code == 409
    assert not_approved.json()["detail"]["code"] == "STATION_NOT_APPROVED"
    restored, fault = audit_entries(entity_type="charging_station")
    assert (fault["action"], fault["old_value"]["status"], fault["new_value"]["status"]) == (
        "STATION_STATUS_CHANGED", "ACTIVE", "MAINTENANCE",
    )
    assert fault["new_value"]["affected_request_ids"] == [request_id]
    assert (restored["old_value"]["status"], restored["new_value"]) == (
        "MAINTENANCE", {"status": "ACTIVE", "expected_back_at": None, "affected_request_ids": []},
    )


def test_hosts_and_admins_list_active_clusters_for_the_station_form_and_users_cannot(db_conn):
    with db_conn.cursor() as cursor:
        first = add_cluster(cursor, "Cụm Hải Châu")
        add_cluster(cursor, "Cụm tạm ngưng", status="INACTIVE")
        second = add_cluster(cursor, "Cụm Sơn Trà")
        host = add_host(cursor)
    db_conn.commit()

    act_as(host)
    as_host = CLIENT.get("/api/v1/clusters")
    act_as(ADMIN)
    as_admin = CLIENT.get("/api/v1/clusters")
    act_as(AuthUser(424242, "USER", "u@sharegrid.vn", "Người dùng"))
    as_user = CLIENT.get("/api/v1/clusters")

    assert as_host.status_code == 200, as_host.text
    assert [(row["cluster_id"], row["name"]) for row in as_host.json()["data"]] == [
        (first, "Cụm Hải Châu"), (second, "Cụm Sơn Trà"),
    ]
    assert set(as_host.json()["data"][0]) == {"cluster_id", "name", "province", "centroid_lat", "centroid_lng"}
    assert as_admin.json() == as_host.json()
    assert as_user.status_code == 403


def test_admin_can_correct_any_station_and_the_audit_names_the_admin(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        host = add_host(cursor)
        station_id, _ = add_station_with_port(cursor, cluster_id)
        own_station(cursor, station_id, host, status="PENDING")
    db_conn.commit()
    act_as(ADMIN)

    response = CLIENT.patch(f"/api/v1/admin/stations/{station_id}", json={"station_power_kw": 44})

    assert response.status_code == 200, response.text
    assert (response.json()["station_power_kw"], response.json()["status"]) == (44, "PENDING")
    [entry] = audit_entries()
    assert (entry["action"], entry["actor_role"], entry["new_value"]) == (
        "STATION_UPDATED", "ADMIN", {"station_power_kw": 44},
    )
