from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import auth
from backend.main import app
from backend.routes import auth as auth_route


ROOT = Path(__file__).resolve().parents[2]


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


def insert_user(db_conn, email, password):
    with db_conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO app_user (role, full_name, email, password_hash) VALUES ('USER', 'Chủ xe', %s, %s) RETURNING user_id",
            (email, auth.hash_password(password)),
        )
        user_id = cursor.fetchone()[0]
    db_conn.commit()
    return user_id


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_change_password_revokes_tokens_issued_before_and_returns_a_new_one(db_conn):
    user_id = insert_user(db_conn, "rotate@example.test", "old-password-1")
    old_token, _ = auth.create_access_token(
        auth.AuthUser(user_id, "USER", "rotate@example.test", "Chủ xe"), now=int(time.time()) - 5
    )
    client = TestClient(app)
    assert client.get("/api/v1/auth/me", headers=bearer(old_token)).status_code == 200

    changed = client.post(
        "/api/v1/auth/change-password",
        headers=bearer(old_token),
        json={"current_password": "old-password-1", "new_password": "new-password-2"},
    )
    assert changed.status_code == 200
    new_token = changed.json()["access_token"]

    revoked = client.get("/api/v1/auth/me", headers=bearer(old_token))
    assert revoked.status_code == 401
    assert revoked.json()["detail"]["code"] == "AUTH_INVALID"
    assert client.get("/api/v1/auth/me", headers=bearer(new_token)).status_code == 200

    with db_conn.cursor() as cursor:
        cursor.execute("SELECT password_changed_at IS NOT NULL FROM app_user WHERE user_id = %s", (user_id,))
        assert cursor.fetchone()[0] is True

    relogin = client.post("/api/v1/auth/login", json={"email": "rotate@example.test", "password": "new-password-2"})
    assert relogin.status_code == 200
    assert client.get("/api/v1/auth/me", headers=bearer(relogin.json()["access_token"])).status_code == 200


def test_tokens_of_users_who_never_changed_password_stay_valid(db_conn):
    user_id = insert_user(db_conn, "steady@example.test", "steady-pass-1")
    token, _ = auth.create_access_token(auth.AuthUser(user_id, "USER", "steady@example.test", "Chủ xe"))
    assert TestClient(app).get("/api/v1/auth/me", headers=bearer(token)).status_code == 200


def test_register_and_change_password_share_the_eight_character_policy(db_conn):
    user_id = insert_user(db_conn, "policy@example.test", "policy-pass-1")
    token, _ = auth.create_access_token(auth.AuthUser(user_id, "USER", "policy@example.test", "Chủ xe"))
    client = TestClient(app)

    short_register = client.post(
        "/api/v1/auth/register",
        json={"full_name": "Khách", "email": "short@example.test", "password": "1234567"},
    )
    assert short_register.status_code == 422
    assert short_register.json()["detail"][0]["msg"] == "Mật khẩu cần từ 8 đến 128 ký tự."

    short_change = client.post(
        "/api/v1/auth/change-password",
        headers=bearer(token),
        json={"current_password": "policy-pass-1", "new_password": "1234567"},
    )
    assert short_change.status_code == 422
    assert short_change.json()["detail"][0]["msg"] == "Mật khẩu mới cần từ 8 đến 128 ký tự."
    assert "1234567" not in short_change.text

    ok_change = client.post(
        "/api/v1/auth/change-password",
        headers=bearer(token),
        json={"current_password": "policy-pass-1", "new_password": "12345678"},
    )
    assert ok_change.status_code == 200


def test_login_limits_fit_a_campus_nat_but_keep_one_account_tight():
    assert auth_route.LOGIN_PER_IP.limit >= 1000
    assert auth_route.LOGIN_PER_ACCOUNT.limit == 20
    assert auth_route.REGISTER_PER_IP.limit >= 200


def test_api_docs_are_hidden_in_production():
    client = TestClient(app)
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert app.openapi()["info"]["title"] == "EV ShareGrid Backend API"


@pytest.mark.parametrize(("env", "expected"), [("development", "/openapi.json"), ("production", "None"), (None, "None")])
def test_api_docs_follow_env_at_startup(env, expected):
    child_env = {k: v for k, v in os.environ.items() if k != "ENV"}
    if env is not None:
        child_env["ENV"] = env
    result = subprocess.run(
        [sys.executable, "-c", "from backend.main import app; print(app.openapi_url, app.docs_url)"],
        cwd=ROOT,
        env=child_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.split()[0] == expected
