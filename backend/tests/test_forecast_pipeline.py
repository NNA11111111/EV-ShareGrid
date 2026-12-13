"""EV-N08: lịch sử check-in thực tế điền 0, lưu dự báo/huấn luyện, route admin."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend import forecast_pipeline as fp
from backend.auth import AuthUser, get_current_user
from backend.main import app

VN = timezone(timedelta(hours=7))
client = TestClient(app)


class Cursor:
    """Cursor giả: trả các lần check-in đầu tiên, ghi lại INSERT/UPDATE."""

    def __init__(self, checkins=()):
        self.checkins = list(checkins)
        self.executed = []
        self.many = []
        self.one = None
        self.next_id = 100

    def execute(self, query, params=()):
        normalized = " ".join(query.split())
        self.executed.append((normalized, params))
        self.many, self.one = [], None
        if "FROM charging_session s" in normalized:
            self.many = [{"request_id": i, "checkin_at": t} for i, t in enumerate(self.checkins)]
        elif normalized.startswith("INSERT INTO forecast_model"):
            self.next_id += 1
            self.one = {"model_id": self.next_id}
        elif normalized.startswith(("INSERT INTO demand_forecast", "UPDATE forecast_model")):
            pass
        else:
            raise AssertionError(f"Unexpected SQL: {normalized}")

    def fetchall(self):
        return self.many

    def fetchone(self):
        return self.one

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Connection:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=VN)


def test_history_counts_first_checkin_per_hour_and_fills_zero():
    cursor = Cursor([at(9, 8, 5), at(9, 8, 40), at(9, 10, 59)])
    history = fp.checkin_history(cursor, 7, at(9, 12, 30))
    assert [(row["hour_start"].hour, row["arrivals"]) for row in history] == [(8, 2), (9, 0), (10, 1), (11, 0)]
    sql, params = cursor.executed[0]
    # Mỗi request một lượt (MIN theo request), mặc định loại phiên mô phỏng.
    assert "MIN(s.start_time)" in sql and "GROUP BY r.request_id" in sql
    assert params[:2] == (7, False)
    assert params[3] == at(9, 12)  # giờ hiện tại chưa trọn vẹn không được tính


def test_history_empty_and_simulated_flag():
    cursor = Cursor()
    assert fp.checkin_history(cursor, 7, at(9, 12), include_simulated=True) == []
    assert cursor.executed[0][1][1] is True
    assert fp.data_label(True) == "SIMULATED" and fp.data_label(False) == "REAL"


def forecast_body(model="HOURLY_MEAN"):
    start = at(9, 12)
    return {"cluster_id": "7", "model": model, "horizon_hours": 2, "metrics": {"mae": 0.4, "rmse": 0.6},
            "warnings": [], "predictions": [
                {"hour_start": (start + timedelta(hours=i)).isoformat(), "pred_arrivals": 2 + i} for i in range(2)]}


def test_run_forecast_stores_model_and_rows(monkeypatch):
    cursor = Cursor([at(9, 8, 5), at(9, 10, 1)])
    monkeypatch.setattr(fp, "connect", lambda: Connection())
    monkeypatch.setattr(fp, "dict_cursor", lambda _: cursor)
    sent = {}

    def fake_post(path, payload, timeout):
        sent.update(path=path, payload=payload)
        return forecast_body()

    monkeypatch.setattr(fp, "_post_ai", fake_post)
    out = fp.run_forecast(7, horizon_hours=2, now=at(9, 12, 5))
    assert sent["path"] == "/ai/forecast"
    assert [h["arrivals"] for h in sent["payload"]["history"]] == [1, 0, 1, 0]
    assert out["model_id"] == 101 and out["data_label"] == "REAL" and out["history_hours"] == 4
    assert out["predictions"][0]["pred_arrivals"] == 2
    inserts = [p for q, p in cursor.executed if q.startswith("INSERT INTO demand_forecast")]
    assert len(inserts) == 2 and all(p[0] == 7 and p[1] == 101 for p in inserts)
    model_sql = next(p for q, p in cursor.executed if q.startswith("INSERT INTO forecast_model"))
    assert '"data_label": "REAL"' in model_sql[-1] and '"mae": 0.4' in model_sql[-1]


def test_run_forecast_without_history_raises(monkeypatch):
    monkeypatch.setattr(fp, "connect", lambda: Connection())
    monkeypatch.setattr(fp, "dict_cursor", lambda _: Cursor())
    with pytest.raises(fp.NoHistoryError):
        fp.run_forecast(7, now=at(9, 12))


def test_run_training_stores_each_model_and_retires_old(monkeypatch):
    cursor = Cursor([at(9, 8, 5), at(9, 10, 1)])
    monkeypatch.setattr(fp, "connect", lambda: Connection())
    monkeypatch.setattr(fp, "dict_cursor", lambda _: cursor)
    monkeypatch.setattr(fp, "_post_ai", lambda path, payload, timeout: {
        "cluster_id": "7", "trained_hours": 4, "trained_until": at(9, 11).isoformat(), "best_model": "HOURLY_MEAN",
        "results": [
            {"requested_model": "HOURLY_MEAN", "model": "HOURLY_MEAN", "metrics": {"mae": 0.5, "rmse": 0.7},
             "warnings": [], "artifact": "/m/h.joblib"},
            {"requested_model": "XGBOOST", "model": "HOURLY_MEAN", "metrics": {"mae": 0.5, "rmse": 0.7},
             "warnings": ["Dưới 336 giờ quan sát, dùng Hourly Mean."], "artifact": "/m/h.joblib"},
        ]})
    out = fp.run_training(7, now=at(9, 12))
    assert out["model_ids"] == [101, 102] and out["best_model"] == "HOURLY_MEAN"
    assert sum(q.startswith("UPDATE forecast_model SET status = 'INACTIVE'") for q, _ in cursor.executed) == 2


def admin_user():
    return AuthUser(1, "ADMIN", "admin@sharegrid.vn", "Admin")


def test_admin_routes_map_pipeline_errors(monkeypatch):
    app.dependency_overrides[get_current_user] = admin_user
    try:
        def no_history(*args, **kwargs):
            raise fp.NoHistoryError("Cụm chưa có lịch sử check-in để dự báo.")

        monkeypatch.setattr(fp, "run_forecast", no_history)
        assert client.post("/api/v1/admin/forecast", json={"cluster_id": 7}).status_code == 409
        monkeypatch.setattr(fp, "run_training", lambda cluster_id, **kw: {"cluster_id": str(cluster_id), **kw})
        ok = client.post("/api/v1/admin/forecast/train", json={"cluster_id": 7, "include_simulated": True})
        assert ok.status_code == 200 and ok.json()["include_simulated"] is True
        assert client.post("/api/v1/admin/forecast/train",
                           json={"cluster_id": 7, "models": ["BEST"]}).status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_admin_forecast_end_to_end_uses_real_checkins(monkeypatch):
    """Route -> pipeline -> AI: lịch sử check-in thật đã điền 0, kết quả được lưu và trả nhãn REAL."""
    import httpx

    cursor = Cursor([datetime.now(VN) - timedelta(hours=3)])
    monkeypatch.setattr(fp, "connect", lambda: Connection())
    monkeypatch.setattr(fp, "dict_cursor", lambda _: cursor)
    monkeypatch.setenv("AI_URL", "http://engine:8001/")
    calls = []

    def post(url, *, json, timeout):
        calls.append((url, json))
        return httpx.Response(200, json={**forecast_body(), "cluster_id": "9",
                                         "warnings": ["Dưới 14 ngày quan sát."]})

    monkeypatch.setattr(fp.httpx, "post", post)
    app.dependency_overrides[get_current_user] = admin_user
    try:
        result = client.post("/api/v1/admin/forecast", json={"cluster_id": 9, "horizon_hours": 2})
    finally:
        app.dependency_overrides.clear()
    assert result.status_code == 200
    body = result.json()
    assert body["model"] == "HOURLY_MEAN" and body["warnings"] and body["data_label"] == "REAL"
    assert body["predictions"][0]["pred_arrivals"] == 2
    url, payload = calls[0]
    assert url == "http://engine:8001/ai/forecast" and payload["model"] == "BEST"
    assert [h["arrivals"] for h in payload["history"]] == [1, 0, 0]
    assert "is_simulated IS FALSE" in cursor.executed[0][0]


def test_admin_forecast_without_history_does_not_call_ai(monkeypatch):
    monkeypatch.setattr(fp, "connect", lambda: Connection())
    monkeypatch.setattr(fp, "dict_cursor", lambda _: Cursor())
    monkeypatch.setenv("AI_URL", "http://engine:8001")
    monkeypatch.setattr(fp.httpx, "post", lambda *a, **k: pytest.fail("unexpected AI call"))
    app.dependency_overrides[get_current_user] = admin_user
    try:
        assert client.post("/api/v1/admin/forecast", json={"cluster_id": 1}).status_code == 409
    finally:
        app.dependency_overrides.clear()
