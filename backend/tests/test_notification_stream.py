"""Ticket 19 (EV-T13): SSE ``GET /api/v1/notifications/stream`` qua PostgreSQL LISTEN/NOTIFY.

Chạy uvicorn thật trong thread (TestClient không đọc được luồng vô hạn) và ghi notification từ
một kết nối DB khác: sự kiện đi qua PostgreSQL chứ không qua bộ nhớ của tiến trình, nên chạy
được với nhiều worker uvicorn.
"""

from __future__ import annotations

import json
import queue
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from backend import notification_stream
from backend.auth import AuthUser, get_current_user
from backend.db import close_pool
from backend.main import app


@pytest.fixture(autouse=True)
def _fresh_pool():
    close_pool()
    yield
    notification_stream.HUB.stop()
    close_pool()
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def server(pg_database_url, monkeypatch):
    monkeypatch.setenv("NOTIFICATION_STREAM_HEARTBEAT_SECONDS", "1")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off",
                            timeout_graceful_shutdown=1)
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not instance.started:
        assert time.monotonic() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    instance.should_exit = True
    thread.join(timeout=10)


def add_user(db_conn, email):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO app_user (role, full_name, email) VALUES ('USER', 'Người dùng', %s) RETURNING user_id",
            (email,),
        )
        user_id = cursor.fetchone()[0]
    db_conn.commit()
    return user_id


def add_notification(db_conn, user_id, title="Lịch sạc đã đổi"):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO notification (user_id, type, title, body) VALUES (%s, 'SCHEDULE_CHANGED', %s, %s) "
            "RETURNING notif_id",
            (user_id, title, f"{title} [Mô phỏng]"),
        )
        notif_id = cursor.fetchone()[0]
    db_conn.commit()
    return notif_id


def read_events(url, headers, events, ready):
    """Đọc luồng SSE, đẩy từng sự kiện (dict các trường) vào ``events``."""
    try:
        _read_events(url, headers, events, ready)
    except httpx.HTTPError:  # server tắt khi test kết thúc
        pass


def _read_events(url, headers, events, ready):
    with httpx.Client(timeout=httpx.Timeout(10, read=30)) as client:
        with client.stream("GET", url, headers=headers) as response:
            events.put(("status", response.status_code, response.headers.get("content-type")))
            ready.set()
            current: dict[str, str] = {}
            for line in response.iter_lines():
                if line == "":
                    if current:
                        events.put(("event", current))
                    current = {}
                    continue
                if line.startswith(":"):
                    events.put(("comment", line))
                    continue
                field, _, value = line.partition(":")
                current[field] = value.removeprefix(" ")


def open_stream(server, headers=None):
    events: queue.Queue = queue.Queue()
    ready = threading.Event()
    threading.Thread(
        target=read_events,
        args=(f"{server}/api/v1/notifications/stream", headers or {}, events, ready),
        daemon=True,
    ).start()
    assert ready.wait(10)
    return events


def next_event(events, timeout):
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        assert remaining > 0, "no SSE event in time"
        item = events.get(timeout=remaining)
        if item[0] == "event" and item[1].get("event") == "notification":
            return item[1]


def test_a_new_notification_is_pushed_over_sse_within_two_seconds(server, db_conn):
    me = add_user(db_conn, "me@sharegrid.vn")
    other = add_user(db_conn, "other@sharegrid.vn")
    add_notification(db_conn, me, "Thông báo cũ")  # đã có trước khi mở luồng: không phát lại
    app.dependency_overrides[get_current_user] = lambda: AuthUser(me, "USER", "me@sharegrid.vn", "Tôi")

    events = open_stream(server)
    assert events.get(timeout=5) == ("status", 200, "text/event-stream; charset=utf-8")
    time.sleep(0.3)  # luồng đã đăng ký LISTEN
    add_notification(db_conn, other, "Của người khác")
    started = time.monotonic()
    notif_id = add_notification(db_conn, me)

    event = next_event(events, timeout=2)
    elapsed = time.monotonic() - started

    assert elapsed <= 2
    assert event["id"] == str(notif_id)
    payload = json.loads(event["data"])
    assert payload["notif_id"] == notif_id
    assert payload["title"] == "Lịch sạc đã đổi"
    assert payload["type"] == "SCHEDULE_CHANGED"
    assert payload["created_at"].endswith("+07:00")


def test_reconnecting_with_last_event_id_replays_missed_notifications(server, db_conn):
    me = add_user(db_conn, "back@sharegrid.vn")
    seen = add_notification(db_conn, me, "Đã xem")
    missed = add_notification(db_conn, me, "Bị lỡ khi mất kết nối")
    app.dependency_overrides[get_current_user] = lambda: AuthUser(me, "USER", "back@sharegrid.vn", "Tôi")

    events = open_stream(server, {"Last-Event-ID": str(seen)})

    event = next_event(events, timeout=2)
    assert event["id"] == str(missed)
    assert json.loads(event["data"])["title"] == "Bị lỡ khi mất kết nối"
