"""Ticket 18 (EV-T12b): báo cáo tháng của HOST cho một trạm (JSON + CSV).

Dữ liệu: các phiên DONE giả lập chèn thẳng vào DB, số liệu kỳ vọng tính tay theo biểu giá
EVN mẫu (MON_SAT: 00–06 1.620 · 06–17:30 2.700 · 17:30–22:30 4.212 · 22:30–24 2.700 đ/kWh).
Chạy trên PostgreSQL thật.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app
from backend.tests.test_tariff_book import (
    add_cluster, add_request, add_slots, add_station_with_port, add_tariffs,
)


TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CLIENT = TestClient(app)


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


def at(day, hour, minute=0, month=11):
    return datetime(2026, month, day, hour, minute, tzinfo=TZ)


def add_host(cursor, email):
    cursor.execute(
        "INSERT INTO app_user (role, full_name, email) VALUES ('HOST', 'Chủ trạm', %s) RETURNING user_id",
        (email,),
    )
    user_id = cursor.fetchone()[0]
    return AuthUser(user_id, "HOST", email, "Chủ trạm")


def add_port(cursor, station_id, code, max_kw=7):
    cursor.execute(
        "INSERT INTO port (station_id, port_code, connector_type, control_type, min_power_kw, "
        "max_power_kw) VALUES (%s, %s, 'Type2', 'CONTINUOUS', 0, %s) RETURNING port_id",
        (station_id, code, max_kw),
    )
    return cursor.fetchone()[0]


def add_session(cursor, request_id, port_id, start, end, energy_kwh, cost_vnd, *,
                stop_reason="COMPLETED", is_simulated=True):
    cursor.execute(
        "INSERT INTO charging_session (request_id, port_id, start_time, end_time, energy_kwh, "
        "cost_energy_vnd, total_vnd, stop_reason, status, is_simulated) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'COMPLETED', %s)",
        (request_id, port_id, start, end, energy_kwh, cost_vnd, cost_vnd, stop_reason, is_simulated),
    )


def seed_november(cursor):
    """Trạm 22 kW của HOST với 4 request trong 11/2026 và nhiễu ngoài phạm vi.

    A (DONE, đúng hạn): đến 10/11 17:00, cần 7 kWh, xe 11 kW; lịch 11/11 00:00–01:00 ở P1 7 kW.
      Tiền theo lịch 7 × 1.620 = 11.340. Sạc ngay từ 17:00 với min(7, 11) = 7 kW trong 1 giờ:
      3,5 × 2.700 + 3,5 × 4.212 = 24.192.
    B (DONE, dừng sớm): đến 11/11 00:00, cần 10 kWh, xe 4 kW; lịch 00:30–01:00 ở P2 4 kW → 2 kWh.
      Tiền theo lịch 2 × 1.620 = 3.240; sạc ngay 4 kW × 0,5 h × 1.620 = 3.240. Thiếu 8 kWh.
    C NO_SHOW, D CANCELLED (không phiên, không lịch active).
    Đỉnh: 00:30 và 00:45 ngày 11/11 có A 7 kW + B 4 kW = 11 kW = 50% trần 22 kW.
    """
    cluster_id = add_cluster(cursor)
    add_tariffs(cursor, cluster_id, valid_from="2026-10-01")
    host = add_host(cursor, "host@sharegrid.vn")
    station_id, p1 = add_station_with_port(cursor, cluster_id)
    cursor.execute("UPDATE charging_station SET owner_id = %s WHERE station_id = %s",
                   (host.user_id, station_id))
    p2 = add_port(cursor, station_id, "P2")

    _, a = add_request(cursor, cluster_id, station_id, arrival=at(10, 17), departure=at(11, 6),
                       energy_kwh=7, max_kw=11, status="DONE")
    add_slots(cursor, a, p1, at(11, 0), 4, power_kw=7)
    add_session(cursor, a, p1, at(11, 0), at(11, 1), 7, 11340)

    _, b = add_request(cursor, cluster_id, station_id, arrival=at(11, 0), departure=at(11, 4),
                       energy_kwh=10, shortfall_kwh=8, max_kw=4, status="DONE")
    add_slots(cursor, b, p2, at(11, 0, 30), 2, power_kw=4)
    add_session(cursor, b, p2, at(11, 0, 30), at(11, 1), 2, 3240, stop_reason="USER_STOPPED")

    add_request(cursor, cluster_id, station_id, arrival=at(12, 8), departure=at(12, 10),
                status="NO_SHOW")
    add_request(cursor, cluster_id, station_id, arrival=at(13, 8), departure=at(13, 10),
                status="CANCELLED")

    # Ngoài tháng: request DONE tháng 10 với phiên và lịch không được tính.
    _, october = add_request(cursor, cluster_id, station_id, arrival=at(30, 8, month=10),
                             departure=at(30, 12, month=10), status="DONE")
    add_slots(cursor, october, p1, at(30, 8, month=10), 4, power_kw=7)
    add_session(cursor, october, p1, at(30, 8, month=10), at(30, 9, month=10), 7, 18900)

    # Trạm của HOST khác trong cùng cụm.
    other_host = add_host(cursor, "other@sharegrid.vn")
    other_station, other_port = add_station_with_port(cursor, cluster_id)
    cursor.execute("UPDATE charging_station SET owner_id = %s WHERE station_id = %s",
                   (other_host.user_id, other_station))
    _, other = add_request(cursor, cluster_id, other_station, arrival=at(11, 1),
                           departure=at(11, 5), status="DONE")
    add_slots(cursor, other, other_port, at(11, 0, 30), 4, power_kw=7)
    add_session(cursor, other, other_port, at(11, 0, 30), at(11, 1, 30), 7, 11340)
    return host, station_id, other_host, other_station


def report(station_id, month="2026-11", **params):
    return CLIENT.get("/api/v1/host/reports/monthly",
                      params={"month": month, "station_id": station_id, **params})


def test_monthly_report_matches_hand_computed_figures_for_simulated_done_sessions(db_conn):
    with db_conn.cursor() as cursor:
        host, station_id, _, _ = seed_november(cursor)
    db_conn.commit()
    app.dependency_overrides[get_current_user] = lambda: host

    response = report(station_id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["station_id"] == station_id
    assert body["month"] == "2026-11"
    assert body["period_start"] == "2026-11-01T00:00:00+07:00"
    assert body["period_end"] == "2026-12-01T00:00:00+07:00"
    assert body["is_simulated"] is True
    assert body["requests"] == {
        "total": 4, "done": 2, "no_show": 1, "cancelled": 1, "failed": 0, "open": 0,
    }
    assert body["energy"] == {
        "total_kwh": 9.0, "simulated_kwh": 9.0, "sessions": 2, "is_simulated": True,
    }
    cost = body["cost"]
    assert cost["scheduled_cost_vnd"] == 14580.0
    assert cost["charge_now_cost_vnd"] == 27432.0
    assert cost["savings_vnd"] == 12852.0
    assert cost["requests_without_reference"] == 0
    peak = body["peak"]
    assert peak["peak_kw"] == 11.0
    assert peak["peak_slot_start"] == "2026-11-11T00:30:00+07:00"
    assert peak["station_power_kw"] == 22.0
    assert peak["peak_pct_of_cap"] == 50.0
    assert peak["slots_over_cap"] == 0
    assert body["on_time"] == {"on_time": 1, "done": 2, "rate": 0.5}
    assert body["no_show"] == {"count": 1, "rate": 0.25}
    assert body["service_fee"]["service_fee_vnd"] is None
    assert body["service_fee"]["note"]


def test_csv_export_has_vietnamese_header_and_simulated_labels(db_conn):
    with db_conn.cursor() as cursor:
        host, station_id, _, _ = seed_november(cursor)
    db_conn.commit()
    app.dependency_overrides[get_current_user] = lambda: host

    response = report(station_id, format="csv")

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert f"bao-cao-tram-{station_id}-2026-11.csv" in response.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert rows[0] == ["Chỉ số", "Giá trị", "Đơn vị", "Ghi chú"]
    by_metric = {row[0]: row[1:] for row in rows[1:]}
    assert by_metric["Tổng điện năng đã nạp"] == ["9.0", "kWh", "Mô phỏng"]
    assert by_metric["Tiền điện theo lịch"] == ["14580.0", "VND", "Mô phỏng"]
    assert by_metric["Tiền điện nếu Sạc ngay"][:2] == ["27432.0", "VND"]
    assert by_metric["Tiết kiệm so với Sạc ngay"][:2] == ["12852.0", "VND"]
    assert by_metric["Đỉnh công suất theo lịch"][:2] == ["11.0", "kW"]
    assert by_metric["Tỷ lệ đúng hạn"][:2] == ["50.0", "%"]
    assert by_metric["Tỷ lệ không đến"][:2] == ["25.0", "%"]
    fee = by_metric["Phí dịch vụ"]
    assert fee[0] == "" and fee[2].startswith("Chưa tính")
    notes = " ".join(row[3] for row in rows[1:]) + " " + response.content.decode("utf-8-sig")
    for column in ("charging_session", "cost_service_vnd", "reference_cost_vnd", "station_id",
                   "NO_SHOW", "DONE", "telemetry"):
        assert column not in notes, column


def test_report_notes_use_plain_words_not_column_names(db_conn):
    with db_conn.cursor() as cursor:
        host, station_id, _, _ = seed_november(cursor)
    db_conn.commit()
    app.dependency_overrides[get_current_user] = lambda: host

    body = report(station_id).json()

    for text in (body["service_fee"]["note"], body["cost"]["method"], body["simulated_note"]):
        for column in ("charging_session", "cost_service_vnd", "reference_cost_vnd", "Σ",
                       "telemetry", "commit"):
            assert column not in text, (column, text)


@pytest.mark.parametrize("name", ["=HYPERLINK(\"http://x\")", "+1+1", "-2+3", "@SUM(A1)", "\tTab"])
def test_csv_cells_that_look_like_formulas_are_neutralised(db_conn, name):
    with db_conn.cursor() as cursor:
        host, station_id, _, _ = seed_november(cursor)
        cursor.execute("UPDATE charging_station SET name = %s WHERE station_id = %s", (name, station_id))
    db_conn.commit()
    app.dependency_overrides[get_current_user] = lambda: host

    response = report(station_id, format="csv")

    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    by_metric = {row[0]: row[1:] for row in rows[1:]}
    assert by_metric["Trạm"][0] == "'" + name
    assert by_metric["Tiết kiệm so với Sạc ngay"][0] == "12852.0"


def test_host_only_sees_reports_of_own_stations(db_conn):
    with db_conn.cursor() as cursor:
        host, station_id, other_host, other_station = seed_november(cursor)
    db_conn.commit()

    app.dependency_overrides[get_current_user] = lambda: host
    foreign = report(other_station)
    foreign_csv = report(other_station, format="csv")
    app.dependency_overrides[get_current_user] = lambda: other_host
    own = report(other_station)
    app.dependency_overrides[get_current_user] = lambda: AuthUser(host.user_id, "USER", "u@x.vn", "Người dùng")
    as_user = report(station_id)

    assert foreign.status_code == 404
    assert foreign.json()["detail"]["code"] == "STATION_NOT_FOUND"
    assert foreign_csv.status_code == 404
    assert own.status_code == 200, own.text
    assert own.json()["energy"]["total_kwh"] == 7.0
    assert as_user.status_code == 403


def test_month_must_be_yyyy_mm(db_conn):
    with db_conn.cursor() as cursor:
        host, station_id, _, _ = seed_november(cursor)
    db_conn.commit()
    app.dependency_overrides[get_current_user] = lambda: host

    assert report(station_id, month="2026-13").status_code == 422
    assert report(station_id, month="11/2026").status_code == 422


def test_month_without_activity_reports_zero_and_null_rates(db_conn):
    with db_conn.cursor() as cursor:
        host, station_id, _, _ = seed_november(cursor)
    db_conn.commit()
    app.dependency_overrides[get_current_user] = lambda: host

    response = report(station_id, month="2026-12")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["period_end"] == "2027-01-01T00:00:00+07:00"
    assert body["requests"]["total"] == 0
    assert body["is_simulated"] is False
    assert body["energy"]["total_kwh"] == 0.0
    assert body["cost"]["savings_vnd"] == 0.0
    assert body["peak"]["peak_kw"] == 0.0 and body["peak"]["peak_slot_start"] is None
    assert body["on_time"]["rate"] is None and body["no_show"]["rate"] is None
