"""CLAUDE.md §8 "0 kết quả stale được commit" (review-spec §(c)1).

Worker đã chụp snapshot cụm, trong lúc AI giải thì input đổi qua route thật (USER hủy request,
HOST đưa cổng vào bảo trì, HOST hạ ``station_power_kw``). Kết quả cũ phải bị loại khi commit
(job SUPERSEDED, không ghi slot nào), lượt mới (job QUEUED do route xếp) chạy lại trên dữ liệu mới.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from backend import ai_contract, worker
from backend.jobs import enqueue_optimization
from backend.tests.test_reoptimize import (  # noqa: F401 - fixture
    _clear_overrides, _client_as, _fresh_pool, ai_answer, cluster,
)


def _make_host_owner(db_conn, station_id):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO app_user (role, full_name, email) VALUES ('HOST', 'Chủ trạm', 'host-stale@sharegrid.vn') "
            "RETURNING user_id"
        )
        host_id = cursor.fetchone()[0]
        cursor.execute("UPDATE charging_station SET owner_id = %s WHERE station_id = %s", (host_id, station_id))
    db_conn.commit()
    return host_id


def _cancel(cluster, host_id):
    return _client_as("USER", cluster["user_id"]).post(f"/api/v1/requests/{cluster['request_id']}/cancel")


def _port_maintenance(cluster, host_id):
    return _client_as("HOST", host_id).patch(
        f"/api/v1/host/ports/{cluster['port_id']}/status", json={"status": "MAINTENANCE"},
    )


def _lower_station_cap(cluster, host_id):
    return _client_as("HOST", host_id).patch(
        f"/api/v1/host/stations/{cluster['station_id']}", json={"station_power_kw": 3},
    )


def _rows(db_conn, sql, params):
    with db_conn.cursor() as cursor:
        cursor.execute(sql, params)
        rows = cursor.fetchall()
    db_conn.commit()
    return rows


@pytest.mark.parametrize("change", [_cancel, _port_maintenance, _lower_station_cap],
                         ids=["user-cancel", "port-maintenance", "station-cap-lowered"])
def test_result_solved_on_an_outdated_snapshot_is_not_committed(
    db_conn, cluster, monkeypatch, _clear_overrides, change,
):
    host_id = _make_host_owner(db_conn, cluster["station_id"])
    rid, pid, slot0 = cluster["request_id"], cluster["port_id"], cluster["slot0"]
    with db_conn.cursor() as cursor:
        first_job = enqueue_optimization(cursor, cluster["cluster_id"], "NEW_BOOKING", request_ids=[rid])
    db_conn.commit()
    calls = []

    def ai(snapshot):
        calls.append(snapshot)
        if len(calls) == 1:  # đang giải lượt cũ thì input đổi (route commit xong)
            response = change(cluster, host_id)
            assert response.status_code == 200, response.text
            # Lời giải dựa trên snapshot cũ: 7 kW cho R ở cổng P1 trong một giờ tới.
            return ai_answer(snapshot, [(rid, pid, slot0 + timedelta(minutes=15 * k), 7) for k in range(1, 5)])
        return ai_answer(snapshot)

    monkeypatch.setattr(ai_contract, "_call_ai", ai)

    assert worker.run_once("stale-test") is True

    status = _rows(db_conn, "SELECT status FROM optimization_job WHERE job_id = %s", (first_job,))[0][0]
    assert status == "SUPERSEDED"
    assert _rows(db_conn, "SELECT COUNT(*) FROM schedule WHERE request_id = %s AND is_active", (rid,))[0][0] == 0
    queued = _rows(db_conn, "SELECT job_id FROM optimization_job WHERE cluster_id = %s AND status = 'QUEUED'",
                   (cluster["cluster_id"],))
    assert len(queued) == 1
    followed = _rows(db_conn, "SELECT superseded_by_job_id FROM optimization_job WHERE job_id = %s", (first_job,))
    assert followed[0][0] == queued[0][0]

    # Lượt mới chạy trên dữ liệu mới và ghi được lịch.
    assert worker.run_until_idle("stale-test") == 1
    assert len(calls) == 2
    assert _rows(db_conn, "SELECT status FROM optimization_job WHERE job_id = %s", (queued[0][0],))[0][0] == "COMPLETED"
    over_cap = _rows(
        db_conn,
        "SELECT COUNT(*) FROM schedule sc JOIN port p ON p.port_id = sc.port_id "
        "JOIN charging_station s ON s.station_id = p.station_id "
        "WHERE sc.is_active AND (sc.power_kw > s.station_power_kw OR p.status <> 'ACTIVE')",
        (),
    )[0][0]
    assert over_cap == 0


def test_input_change_committed_while_the_result_is_being_written_rolls_the_write_back(
    db_conn, cluster, monkeypatch,
):
    """Route commit đúng lúc lượt tối ưu đang ghi lịch (ví dụ lượt chờ khóa hàng request của
    route): phần đã ghi được hoàn tác, job SUPERSEDED."""
    rid, pid, slot0 = cluster["request_id"], cluster["port_id"], cluster["slot0"]
    with db_conn.cursor() as cursor:
        first_job = enqueue_optimization(cursor, cluster["cluster_id"], "NEW_BOOKING", request_ids=[rid])
    db_conn.commit()
    original_save = ai_contract.save_schedule_version

    def save_then_change(cursor, **kwargs):
        run_id = original_save(cursor, **kwargs)
        with db_conn.cursor() as other:  # kết nối khác: thay đổi của route, commit ngay
            enqueue_optimization(other, cluster["cluster_id"], "PORT_FAULT")
        db_conn.commit()
        return run_id

    monkeypatch.setattr(ai_contract, "save_schedule_version", save_then_change)
    monkeypatch.setattr(ai_contract, "_call_ai",
                        lambda snapshot: ai_answer(snapshot, [(rid, pid, slot0 + timedelta(minutes=15), 7)]))

    assert worker.run_once("stale-test") is True

    assert _rows(db_conn, "SELECT status FROM optimization_job WHERE job_id = %s", (first_job,))[0][0] == "SUPERSEDED"
    assert _rows(db_conn, "SELECT COUNT(*) FROM schedule WHERE request_id = %s", (rid,))[0][0] == 0
    assert _rows(db_conn, "SELECT COUNT(*) FROM optimization_run WHERE cluster_id = %s",
                 (cluster["cluster_id"],))[0][0] == 0
