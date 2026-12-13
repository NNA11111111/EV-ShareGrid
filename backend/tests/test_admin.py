from datetime import datetime, timezone

from fastapi.testclient import TestClient

from backend.auth import AuthUser, get_current_user
from backend.main import app
from backend.routes import admin


client = TestClient(app)


class AdminCursor:
    def __init__(self, *, station_has_coordinates=True):
        self.station_has_coordinates = station_has_coordinates
        self.one = None
        self.many = []
        self.executed = []

    def execute(self, query, params=()):
        normalized = " ".join(query.split())
        self.executed.append((normalized, params))
        self.one = None
        self.many = []
        if "UPDATE grid_cluster" in normalized:
            self.one = {"cluster_id": 7, "grid_limit_kw": params[0]}
        elif "SELECT station_id, cluster_id, lat, lng, name, status, verified FROM charging_station" in normalized:
            self.one = {
                "station_id": 10,
                "cluster_id": 7,
                "lat": 16.05 if self.station_has_coordinates else None,
                "lng": 108.2 if self.station_has_coordinates else None,
            }
        elif "UPDATE charging_station SET verified" in normalized:
            self.one = {"status": params[1]}
        elif "SELECT cluster_id FROM grid_cluster" in normalized:
            self.one = {"cluster_id": 7}
        elif "df.forecast_id" in normalized and "FROM demand_forecast" in normalized:
            self.many = [{
                "forecast_id": 5,
                "cluster_id": 7,
                "generated_at": datetime(2026, 11, 19, tzinfo=timezone.utc),
                "hour_start": datetime(2026, 11, 19, 10, tzinfo=timezone.utc),
                "pred_arrivals": 3.5,
                "model_id": 1,
                "model_name": "Hourly Mean",
                "model_version": "1",
                "algorithm": "HOURLY_MEAN",
                "metrics_json": {"mae": 0.5},
            }]
        elif normalized.startswith(("DELETE ", "INSERT ")):
            pass
        else:
            raise AssertionError(f"Unexpected SQL: {normalized}")

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.many

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False


class AdminConnection:
    def __init__(self, **kwargs):
        self.fake_cursor = AdminCursor(**kwargs)
        self.closed = False

    def cursor(self, **kwargs):
        return self.fake_cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def close(self):
        self.closed = True


def setup(monkeypatch, *, station_has_coordinates=True):
    connection = AdminConnection(station_has_coordinates=station_has_coordinates)
    monkeypatch.setattr(admin, "connect", lambda: connection)
    monkeypatch.setattr(admin, "dict_cursor", lambda conn: conn.cursor())
    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        lambda: AuthUser(1, "ADMIN", "admin@sharegrid.vn", "Admin"),
    )
    return connection


def mock_optimizer(monkeypatch, calls=None):
    if calls is None:
        calls = []
    # Route xếp job trong transaction của nó (worker tối ưu sau): thay hàng đợi bằng bản ghi lời gọi.
    monkeypatch.setattr(
        admin,
        "enqueue_optimization",
        lambda cursor, cluster_id, trigger_type, **kwargs: calls.append((cluster_id, trigger_type)) or 41,
    )
    return calls


# Đổi trần cụm → xếp job GRID_LIMIT_CHANGED: test trên DB thật ở test_admin_crud_audit.py.


def test_admin_cannot_verify_station_without_coordinates(monkeypatch):
    connection = setup(monkeypatch, station_has_coordinates=False)
    calls = mock_optimizer(monkeypatch)

    response = client.patch("/api/v1/admin/stations/10/verify", json={"verified": True})

    assert response.status_code == 409
    assert not any("UPDATE charging_station SET verified" in sql for sql, _ in connection.fake_cursor.executed)
    assert calls == []


def test_admin_forecast_reads_schema_backed_fields(monkeypatch):
    setup(monkeypatch)

    response = client.get("/api/v1/admin/forecast?cluster_id=7&limit=24")

    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert response.json()["forecasts"][0]["algorithm"] == "HOURLY_MEAN"
