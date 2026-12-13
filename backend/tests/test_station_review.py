from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.routes.admin import review_warnings
from backend.tests.test_admin_crud_audit import ADMIN, act_as, add_host, own_station
from backend.tests.test_tariff_book import add_cluster, add_station_with_port, add_tariffs


CLIENT = TestClient(app)
MIGRATION = Path(__file__).resolve().parents[2] / "database" / "migrations" / "360_host_station_source_type.sql"


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def pending(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        add_tariffs(cursor, cluster_id)
        station_id, port_id = add_station_with_port(cursor, cluster_id)
        own_station(cursor, station_id, add_host(cursor), status="PENDING")
    db_conn.commit()
    return {"cluster_id": cluster_id, "station_id": station_id, "port_id": port_id}


def execute(db_conn, query, params=()):
    with db_conn.cursor() as cursor:
        cursor.execute(query, params)
    db_conn.commit()


def station_status(db_conn, station_id):
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT status, verified FROM charging_station WHERE station_id = %s", (station_id,))
        row = cursor.fetchone()
    db_conn.commit()
    return row


@pytest.mark.parametrize("power", [0])
def test_station_without_power_cap_cannot_be_approved(db_conn, pending, power):
    execute(db_conn, "UPDATE charging_station SET station_power_kw = %s WHERE station_id = %s",
            (power, pending["station_id"]))
    act_as(ADMIN)

    response = CLIENT.patch(f"/api/v1/admin/stations/{pending['station_id']}/verify", json={"verified": True})

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "STATION_POWER_MISSING"
    assert station_status(db_conn, pending["station_id"]) == ("PENDING", False)


@pytest.mark.parametrize("port_status", ["MAINTENANCE", "OFFLINE", None])
def test_station_without_active_port_cannot_be_approved(db_conn, pending, port_status):
    if port_status is None:
        execute(db_conn, "DELETE FROM port WHERE port_id = %s", (pending["port_id"],))
    else:
        execute(db_conn, "UPDATE port SET status = %s WHERE port_id = %s", (port_status, pending["port_id"]))
    act_as(ADMIN)

    response = CLIENT.patch(f"/api/v1/admin/stations/{pending['station_id']}/verify", json={"verified": True})

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "STATION_NO_ACTIVE_PORT"
    assert station_status(db_conn, pending["station_id"]) == ("PENDING", False)


def test_ready_station_is_still_approved(db_conn, pending):
    act_as(ADMIN)

    response = CLIENT.patch(f"/api/v1/admin/stations/{pending['station_id']}/verify", json={"verified": True})

    assert response.status_code == 200, response.text
    assert station_status(db_conn, pending["station_id"]) == ("ACTIVE", True)


def test_pending_list_carries_review_warnings_for_province_and_cluster_cap(db_conn, pending):
    execute(db_conn, "UPDATE charging_station SET province = 'Cần Thơ', station_power_kw = 600 "
            "WHERE station_id = %s", (pending["station_id"],))
    act_as(ADMIN)

    response = CLIENT.get("/api/v1/admin/stations", params={"status": "PENDING"})

    assert response.status_code == 200, response.text
    [station] = [row for row in response.json()["data"] if row["station_id"] == pending["station_id"]]
    assert station["cluster_province"] == "Đà Nẵng"
    assert station["port_count"] == 1 and station["active_port_count"] == 1
    codes = {warning["code"]: warning for warning in station["review_warnings"]}
    assert set(codes) == {"PROVINCE_MISMATCH", "STATION_CAP_OVER_CLUSTER"}
    assert all(warning["blocking"] is False for warning in codes.values())
    assert "Cần Thơ" in codes["PROVINCE_MISMATCH"]["message"]
    assert "600 kW" in codes["STATION_CAP_OVER_CLUSTER"]["message"]
    assert "500 kW" in codes["STATION_CAP_OVER_CLUSTER"]["message"]


@pytest.mark.parametrize("province", ["Đà Nẵng", "TP. Đà Nẵng", "thành phố đà nẵng", " Đà  Nẵng "])
def test_province_spelling_variants_do_not_warn(province):
    warnings = review_warnings({
        "lat": 16.0, "lng": 108.0, "station_power_kw": 22, "active_port_count": 1,
        "province": province, "cluster_province": "Đà Nẵng", "cluster_id": 1,
        "cluster_grid_limit_kw": 500,
    })
    assert warnings == []


def test_station_registered_by_a_host_is_labelled_as_declared_by_its_operator(db_conn):
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        host = add_host(cursor)
    db_conn.commit()
    act_as(host)

    response = CLIENT.post("/api/v1/host/stations", json={
        "cluster_id": cluster_id, "name": "Trạm chủ trạm", "address": "1 Lê Duẩn",
        "province": "Đà Nẵng", "lat": 16.07, "lng": 108.22, "station_power_kw": 22,
    })

    assert response.status_code == 201, response.text
    with db_conn.cursor() as cursor:
        cursor.execute("SELECT source_type, source_ref, field_sources->>'coordinates' "
                       "FROM charging_station WHERE station_id = %s", (response.json()["station_id"],))
        row = cursor.fetchone()
    db_conn.commit()
    assert row == ("REAL", "HOST_SELF_DECLARED", "NHA_VAN_HANH")


def test_migration_relabels_only_host_registered_stations_left_as_survey(db_conn):
    host_fields = ('{"coordinates": "NHA_VAN_HANH", "open_hours": "NHA_VAN_HANH", '
                   '"station_power_kw": "NHA_VAN_HANH", "service_fee_vnd": "NHA_VAN_HANH"}')
    with db_conn.cursor() as cursor:
        cluster_id = add_cluster(cursor)
        host = add_host(cursor)
        host_station, _ = add_station_with_port(cursor, cluster_id)
        survey_station, _ = add_station_with_port(cursor, cluster_id)
        cursor.execute(
            "UPDATE charging_station SET owner_id = %s, source_type = 'SURVEY', source_ref = NULL, "
            "osm_id = NULL, field_sources = %s::jsonb WHERE station_id = %s",
            (host.user_id, host_fields, host_station),
        )
        cursor.execute(
            "UPDATE charging_station SET owner_id = %s, source_type = 'SURVEY', source_ref = 'OSM', "
            "field_sources = '{\"coordinates\": \"NIEM_YET\"}'::jsonb WHERE station_id = %s",
            (host.user_id, survey_station),
        )
        cursor.execute(MIGRATION.read_text(encoding="utf-8"))
        cursor.execute(
            "SELECT station_id, source_type FROM charging_station WHERE station_id IN (%s, %s) "
            "ORDER BY station_id",
            (host_station, survey_station),
        )
        rows = dict(cursor.fetchall())
    db_conn.rollback()
    assert rows == {host_station: "REAL", survey_station: "SURVEY"}
