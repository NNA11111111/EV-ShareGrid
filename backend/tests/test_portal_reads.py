from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.auth import AuthUser, get_current_user
from backend.main import app
from backend.routes import admin, host, requests


client = TestClient(app)


class ReadConnection:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []
        self.closed = False

    def execute(self, sql, params=()):
        self.executed.append((sql, params))

    def fetchall(self):
        return self.rows

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def setup(monkeypatch, module, role, rows, user_id=41):
    connection = ReadConnection(rows)
    monkeypatch.setattr(module, "connect", lambda: connection)
    monkeypatch.setattr(module, "dict_cursor", lambda conn: conn)
    monkeypatch.setitem(
        app.dependency_overrides, get_current_user,
        lambda: AuthUser(user_id, role, "test@example.test", "Test"),
    )
    return connection


def test_requests_me_uses_authenticated_user_and_validates_limit(monkeypatch):
    db = setup(monkeypatch, requests, "USER", [{"request_id": 8}])
    response = client.get("/api/v1/requests/me?limit=1&user_id=10")
    assert response.json() == {"count": 1, "data": [{"request_id": 8}]}
    query, params = db.executed[0]
    assert "WHERE r.user_id = %s" in query
    assert params == (41, 1)
    assert db.closed
    assert client.get("/api/v1/requests/me?limit=201").status_code == 422


def test_host_stations_filters_owner_and_embeds_owned_ports(monkeypatch):
    owned = [{"station_id": 12, "ports": [{"port_id": 32, "status": "ACTIVE"}]}]
    db = setup(monkeypatch, host, "HOST", owned, user_id=7)
    response = client.get("/api/v1/host/stations?owner_id=99")
    assert response.json() == {"count": 1, "data": owned}
    query, params = db.executed[0]
    assert "WHERE s.owner_id = %s" in query
    assert "station_id = s.station_id" in query
    assert params == (7,)
    other = setup(monkeypatch, host, "HOST", [], user_id=99)
    assert client.get("/api/v1/host/stations?owner_id=7").json()["data"] == []
    assert other.executed[0][1] == (99,)


def test_admin_station_status_filter(monkeypatch):
    db = setup(monkeypatch, admin, "ADMIN", [{"station_id": 12, "status": "PENDING"}])
    result = client.get("/api/v1/admin/stations?status=PENDING")
    body = result.json()
    assert body["count"] == 1
    assert body["data"][0]["station_id"] == 12 and body["data"][0]["status"] == "PENDING"
    assert isinstance(body["data"][0]["review_warnings"], list)
    assert db.executed[0][1] == ("PENDING", "PENDING")
    assert client.get("/api/v1/admin/stations?status=REJECTED").status_code == 422


def test_admin_clusters_load_active_tariff_windows(monkeypatch):
    rows = [{"cluster_id": 1, "tariffs": [{"day_type": "MON_SAT", "price_vnd_kwh": 1620}]}]
    db = setup(monkeypatch, admin, "ADMIN", rows)
    assert client.get("/api/v1/admin/clusters").json()["data"] == rows
    assert "CURRENT_DATE BETWEEN valid_from AND valid_to" in db.executed[0][0]


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/v1/host/stations"),
    ("GET", "/api/v1/admin/clusters"),
    ("GET", "/api/v1/admin/stations?status=PENDING"),
    ("POST", "/api/v1/admin/forecast"),
])
def test_user_cannot_access_portal_routes(monkeypatch, method, path):
    db = setup(monkeypatch, admin, "USER", [])
    assert client.request(method, path, json={"cluster_id": 1}).status_code == 403
    assert db.executed == []


def test_host_cannot_read_user_bookings(monkeypatch):
    db = setup(monkeypatch, requests, "HOST", [])
    assert client.get("/api/v1/requests/me").status_code == 403
    assert db.executed == []
