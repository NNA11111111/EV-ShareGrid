"""EV-N06 phía Backend: gửi cam kết cho AI, gọi /ai/feasibility khi đặt lịch, báo khẩn khi phá cam kết."""

from datetime import datetime
from decimal import Decimal

import httpx
import pytest

from ai_engine.schemas import FeasibilityResponse
from backend import ai_contract
from backend.ai_contract import build_cluster_snapshot, check_booking_feasibility, save_schedule_version
from backend.routes import requests as requests_route
from backend.tests.test_ai_contract import TZ, SnapshotCursor
from backend.tests.test_requests import CLIENT, install_fake_services

NOW = datetime(2026, 11, 18, 17, 7, tzinfo=TZ)


class CommitCursor(SnapshotCursor):
    """SnapshotCursor với request có cam kết; status đổi được để kiểm khi nào gửi cam kết."""

    def __init__(self, status="CHARGING"):
        super().__init__()
        self.status = status
        self.closed = False

    def execute(self, query, params=()):
        super().execute(query, params)
        if "FROM charging_request cr" in " ".join(query.split()):
            self.many[0].update({
                "status": self.status,
                "committed_kwh": Decimal("10.000000"),
                "commit_until": datetime(2026, 11, 18, 18, 0, tzinfo=TZ),
                "hourly_rounding": True,
            })

    def close(self):
        self.closed = True


def test_snapshot_sends_commitment_only_for_confirmed_or_charging():
    charging = build_cluster_snapshot(CommitCursor("CHARGING"), 7, 1, snapshot_time=NOW)["requests"][0]
    assert charging["committed_kwh"] == 10
    assert charging["commit_until"] == "2026-11-18T18:00:00+07:00"
    assert charging["hourly_rounding"] is True
    pending = build_cluster_snapshot(CommitCursor("PENDING"), 7, 1, snapshot_time=NOW)["requests"][0]
    assert pending["committed_kwh"] is None and pending["commit_until"] is None


class ReadConnection:
    def __init__(self):
        self.cursor_obj = CommitCursor()
        self.rollbacks = 0
        self.closed = False

    def cursor(self, **kwargs):
        return self.cursor_obj

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def feasibility_body() -> dict:
    option = {"kind": "AS_REQUESTED", "station_id": "10", "arrival_time": "2026-11-18T17:00:00+07:00",
              "departure_time": "2026-11-18T18:00:00+07:00", "expected_kwh": 4, "shortfall_kwh": 6,
              "estimated_cost_vnd": 9600, "explanation": "Còn thiếu 6 kWh."}
    return FeasibilityResponse.model_validate({
        "request_id": "31", "status": "PARTIAL", "energy_needed_kwh": 10, "requested": option,
        "alternatives": [{**option, "kind": "OTHER_STATION", "station_id": "11", "expected_kwh": 10,
                          "shortfall_kwh": 0, "explanation": "Sạc ở trạm 11 cùng cụm: đủ nhu cầu."}],
        "commitments_kept": True, "solve_ms": 12}).model_dump(mode="json")


def test_check_feasibility_posts_read_only_snapshot_with_short_timeout(monkeypatch):
    connection = ReadConnection()
    monkeypatch.setattr(ai_contract, "connect", lambda: connection)
    monkeypatch.setenv("AI_URL", "http://ai-engine.test/")
    calls = []

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return feasibility_body()

    def fake_post(url, *, json, timeout):
        calls.append((url, json, timeout))
        return Response()

    monkeypatch.setattr(ai_contract.httpx, "post", fake_post)
    result = check_booking_feasibility(7, 31, snapshot_time=NOW)
    assert result["status"] == "PARTIAL"
    assert result["alternatives"][0]["station_id"] == "11"
    url, body, timeout = calls[0]
    assert url == "http://ai-engine.test/ai/feasibility"
    assert timeout == ai_contract.FEASIBILITY_TIMEOUT_SECONDS == 3.0
    assert body["request_id"] == 31 and body["snapshot"]["input_version"] == 0
    # Chỉ đọc: không khóa cụm, không tạo job, rollback và đóng kết nối.
    assert not any("pg_advisory_xact_lock" in sql or "INSERT" in sql for sql, _ in connection.cursor_obj.executed)
    assert connection.rollbacks == 1 and connection.closed and connection.cursor_obj.closed


@pytest.mark.parametrize("failure", ["timeout", "http500", "bad_json", "no_url"])
def test_check_feasibility_never_blocks_booking(monkeypatch, failure):
    monkeypatch.setattr(ai_contract, "connect", ReadConnection)
    if failure == "no_url":
        monkeypatch.delenv("AI_URL", raising=False)
    else:
        monkeypatch.setenv("AI_URL", "http://ai-engine.test")

    class Response:
        status_code = 500 if failure == "http500" else 200

        @staticmethod
        def json():
            return {"unexpected": True}

    def fake_post(url, *, json, timeout):
        if failure == "timeout":
            raise httpx.TimeoutException("slow")
        return Response()

    monkeypatch.setattr(ai_contract.httpx, "post", fake_post)
    assert check_booking_feasibility(7, 31, snapshot_time=NOW) is None


def test_booking_returns_feasibility_and_hourly_rounding_is_stored(monkeypatch):
    booking_db, _, calls, payload = install_fake_services(monkeypatch)
    seen = []
    monkeypatch.setattr(requests_route, "check_booking_feasibility",
                        lambda cluster_id, request_id: seen.append((cluster_id, request_id)) or feasibility_body())
    response = CLIENT.post("/api/v1/requests", json={**payload, "hourly_rounding": True})
    # Luồng đặt lịch qua hàng đợi: 202 {request_id, job_id, status: QUEUED} kèm feasibility.
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "QUEUED"
    assert seen == [(7, 31)]
    assert response.json()["feasibility"]["alternatives"][0]["kind"] == "OTHER_STATION"
    insert = next(params for sql, params in booking_db.fake_cursor.executed if "INSERT INTO charging_request" in sql)
    assert "hourly_rounding" in next(sql for sql, _ in booking_db.fake_cursor.executed
                                     if "INSERT INTO charging_request" in sql)
    assert insert[-1] is True


class SaveCursor:
    def __init__(self, old_shortfall):
        self.old_shortfall = old_shortfall
        self.executed = []
        self.one = None
        self.many = []

    def execute(self, query, params=()):
        normalized = " ".join(query.split())
        self.executed.append((normalized, params))
        self.one, self.many = None, []
        if "SELECT request_id, user_id, shortfall_kwh FROM charging_request" in normalized:
            self.many = [{"request_id": 31, "user_id": 3, "shortfall_kwh": self.old_shortfall}]
        elif "FROM run_request rr" in normalized:
            self.many = [{"request_id": 31, "shortfall_kwh": self.old_shortfall}]
        elif "FROM schedule sc" in normalized:
            self.many = []
        elif "RETURNING run_id" in normalized:
            self.one = (901,)

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.many


def save(old_shortfall, met):
    cursor = SaveCursor(Decimal(old_shortfall))
    snapshot = {"requests": [{"request_id": 31, "committed_kwh": 10.0, "energy_needed_kwh": 12.0}],
                "stations": [{"ports": [{"port_id": 20}]}]}
    response = {
        "status": "FALLBACK", "algorithm": "LLF", "solve_ms": 5,
        "kpi": {"total_shortfall_kwh": 5, "total_cost_vnd": 1, "peak_power_kw": 7, "on_time_rate": 0,
                "cap_violations": 0, "commitment_breaches": int(not met)},
        "request_results": [{"request_id": "31", "allocated_kwh": 7, "shortfall_kwh": 5, "expected_soc": 50,
                             "estimated_cost_vnd": 1, "explanation": "Không giữ được cam kết 10 kWh.",
                             "committed_kwh": 10, "commitment_met": met}],
        "schedules": [],
    }
    save_schedule_version(cursor, cluster_id=7, job_id=1, input_version=2, snapshot=snapshot,
                          ai_response=response, snapshot_time=NOW, trigger_type="PORT_FAULT")
    return [params for sql, params in cursor.executed if "INSERT INTO notification" in sql], cursor.executed


def test_newly_broken_commitment_sends_one_urgent_notification():
    notes, executed = save(old_shortfall="1", met=False)  # Lượt trước cấp 11 kWh ≥ 10 đã cam kết.
    assert len(notes) == 1
    assert notes[0][2].startswith("Khẩn")
    assert any("'COMMITMENT_BROKEN'" in sql for sql, _ in executed)
    assert not any("'SCHEDULE_CHANGED'" in sql for sql, _ in executed)


def test_already_broken_commitment_is_not_notified_again():
    notes, executed = save(old_shortfall="5", met=False)  # Lượt trước đã thiếu so với cam kết.
    assert not any("'COMMITMENT_BROKEN'" in sql for sql, _ in executed)
    assert notes == []
