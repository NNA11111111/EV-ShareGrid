"""Ticket 04: đăng nhập ưu tiên hash trong DB, rate-limit theo (email, IP), chặn DEV bypass ở production."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend import auth
from backend.main import app
from backend.routes import auth as auth_route


DEMO_EMAIL = "user1@sharegrid.vn"
SEED_PASSWORD = "seed-password-123"


@pytest.fixture(autouse=True)
def auth_env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-only-signing-secret-with-32-bytes")
    monkeypatch.setenv("JWT_TTL_MINUTES", "15")
    monkeypatch.setenv("DEV_AUTH_BYPASS", "0")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("AUTH_PASSWORD_HASHES_JSON", raising=False)
    auth_route.reset_rate_limits()
    yield
    auth_route.reset_rate_limits()


def seed_env_hashes(monkeypatch, email=DEMO_EMAIL, password=SEED_PASSWORD):
    monkeypatch.setenv(
        "AUTH_PASSWORD_HASHES_JSON",
        json.dumps({email: auth.hash_password(password, salt=b"0123456789abcdef")}),
    )


def insert_user(db_conn, email=DEMO_EMAIL, password_hash=None, role="USER"):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO app_user (role, full_name, email, password_hash) VALUES (%s, %s, %s, %s) RETURNING user_id",
            (role, "Người dùng demo", email, password_hash),
        )
        user_id = cursor.fetchone()[0]
    db_conn.commit()
    return user_id


def login(client, email, password, ip="203.0.113.7"):
    return client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers={"X-Forwarded-For": ip},
    )


def test_changed_demo_password_replaces_env_seed(monkeypatch, db_conn):
    seed_env_hashes(monkeypatch)
    insert_user(db_conn)
    client = TestClient(app)

    first = login(client, DEMO_EMAIL, SEED_PASSWORD)
    assert first.status_code == 200
    token = first.json()["access_token"]

    changed = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": SEED_PASSWORD, "new_password": "brand-new-pass-456"},
    )
    assert changed.status_code == 200

    assert login(client, DEMO_EMAIL, "brand-new-pass-456").status_code == 200
    assert login(client, DEMO_EMAIL, SEED_PASSWORD).status_code == 401


def test_login_and_register_work_without_env_hashes(db_conn):
    insert_user(db_conn, "owner@example.test", auth.hash_password("db-password-789"))
    client = TestClient(app)

    assert login(client, "owner@example.test", "db-password-789").status_code == 200
    assert login(client, "owner@example.test", "wrong-password").status_code == 401
    assert login(client, "nobody@example.test", "db-password-789").status_code == 401
    registered = client.post(
        "/api/v1/auth/register",
        json={"full_name": "Chủ xe mới", "email": "new@example.test", "password": "new-user-pass-1"},
    )
    assert registered.status_code == 200


def test_many_accounts_behind_one_ip_are_not_throttled_but_one_email_is(db_conn):
    shared_hash = auth.hash_password("shared-pass-123")
    emails = [f"driver{n}@example.test" for n in range(25)]
    for email in emails:
        insert_user(db_conn, email, shared_hash)
    client = TestClient(app)

    assert [login(client, email, "shared-pass-123").status_code for email in emails] == [200] * 25

    wrong = [login(client, emails[0], "wrong-password").status_code for _ in range(21)]
    assert wrong == [401] * 20 + [429]
    assert login(client, emails[1], "shared-pass-123").status_code == 200


def test_behind_proxy_headers_each_client_ip_has_its_own_quota(db_conn):
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    insert_user(db_conn, "shared@example.test", auth.hash_password("shared-pass-123"))
    client = TestClient(ProxyHeadersMiddleware(app, trusted_hosts="*"))

    for _ in range(20):
        login(client, "shared@example.test", "wrong-password", ip="198.51.100.1")
    assert login(client, "shared@example.test", "wrong-password", ip="198.51.100.1").status_code == 429
    assert login(client, "shared@example.test", "shared-pass-123", ip="198.51.100.2").status_code == 200


def test_login_attempts_do_not_consume_registration_quota(db_conn):
    client = TestClient(app)
    for _ in range(21):
        login(client, "ghost@example.test", "wrong-password")

    registered = client.post(
        "/api/v1/auth/register",
        json={"full_name": "Khách", "email": "guest@example.test", "password": "guest-pass-123"},
    )
    assert registered.status_code == 200


@pytest.mark.parametrize("env", [None, "production", "PRODUCTION"])
def test_dev_bypass_is_ignored_in_production(monkeypatch, db_conn, env):
    if env is not None:
        monkeypatch.setenv("ENV", env)
    monkeypatch.setenv("DEV_AUTH_BYPASS", "1")
    user_id = insert_user(db_conn, DEMO_EMAIL, auth.hash_password("real-password-1"), role="ADMIN")
    monkeypatch.setenv("DEV_AUTH_USER_ID", str(user_id))
    client = TestClient(app)

    assert client.get("/api/v1/auth/me").status_code == 401
    assert login(client, DEMO_EMAIL, "any-password").status_code == 401


def test_dev_bypass_still_works_in_development(monkeypatch, db_conn):
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("DEV_AUTH_BYPASS", "1")
    user_id = insert_user(db_conn, DEMO_EMAIL, auth.hash_password("real-password-1"))
    monkeypatch.setenv("DEV_AUTH_USER_ID", str(user_id))

    response = TestClient(app).get("/api/v1/auth/me")
    assert response.status_code == 200 and response.json()["user_id"] == user_id


def test_backend_refuses_to_start_with_dev_bypass_in_production(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("DEV_AUTH_BYPASS", "1")

    with pytest.raises(RuntimeError, match="DEV_AUTH_BYPASS"):
        with TestClient(app):
            pass

    monkeypatch.setenv("DEV_AUTH_BYPASS", "0")
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
