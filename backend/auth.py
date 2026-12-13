"""Authentication helpers for signed, short-lived backend access tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, Request

from backend.db import connect, dict_cursor
from backend.errors import api_error


logger = logging.getLogger(__name__)

DEMO_EMAILS = ("user1@sharegrid.vn", "host1@sharegrid.vn", "admin@sharegrid.vn")
ISSUER = "ev-sharegrid"
PBKDF2_ITERATIONS = 310_000


@dataclass(frozen=True)
class AuthUser:
    user_id: int
    role: str
    email: str
    full_name: str


class AuthConfigurationError(RuntimeError):
    """Required authentication secrets or password hashes are unavailable."""


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _jwt_secret() -> bytes:
    secret = os.getenv("JWT_SECRET", "").encode("utf-8")
    if len(secret) < 32:
        raise AuthConfigurationError("JWT_SECRET must contain at least 32 bytes")
    return secret


def token_lifetime_seconds() -> int:
    try:
        minutes = int(os.getenv("JWT_TTL_MINUTES", "60"))
    except ValueError as exc:
        raise AuthConfigurationError("JWT_TTL_MINUTES must be an integer") from exc
    if not 1 <= minutes <= 1440:
        raise AuthConfigurationError("JWT_TTL_MINUTES must be between 1 and 1440")
    return minutes * 60


def create_access_token(user: AuthUser, *, now: int | None = None) -> tuple[str, int]:
    issued_at = int(time.time()) if now is None else int(now)
    expires_at = issued_at + token_lifetime_seconds()
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "iss": ISSUER,
        "sub": str(user.user_id),
        "role": user.role,
        "iat": issued_at,
        "exp": expires_at,
    }
    signing_input = f"{_b64encode(json.dumps(header, separators=(',', ':')).encode())}.{_b64encode(json.dumps(payload, separators=(',', ':')).encode())}"
    signature = hmac.new(_jwt_secret(), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64encode(signature)}", expires_at - issued_at


def decode_access_token(token: str, *, now: int | None = None) -> dict[str, Any]:
    try:
        encoded_header, encoded_payload, encoded_signature = token.split(".")
        signing_input = f"{encoded_header}.{encoded_payload}"
        expected = hmac.new(_jwt_secret(), signing_input.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64decode(encoded_signature)):
            raise ValueError("bad signature")
        header = json.loads(_b64decode(encoded_header))
        claims = json.loads(_b64decode(encoded_payload))
        current_time = int(time.time()) if now is None else int(now)
        if header != {"alg": "HS256", "typ": "JWT"}:
            raise ValueError("unsupported token header")
        if claims.get("iss") != ISSUER or int(claims["exp"]) <= current_time:
            raise ValueError("expired or invalid token")
        if int(claims["iat"]) > current_time or claims.get("role") not in {"USER", "HOST", "ADMIN"}:
            raise ValueError("invalid token claims")
        claims["sub"] = int(claims["sub"])
        return claims
    except AuthConfigurationError:
        raise
    except Exception as exc:
        raise ValueError("invalid or expired access token") from exc


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """Create the server-configured PBKDF2 format used in AUTH_PASSWORD_HASHES_JSON."""
    salt_value = secrets.token_bytes(16) if salt is None else salt
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_value, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt_value.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, raw_iterations, salt_hex, digest_hex = encoded.split("$", 3)
        iterations = int(raw_iterations)
        if algorithm != "pbkdf2_sha256" or not 100_000 <= iterations <= 2_000_000:
            return False
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), iterations)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def configured_password_hashes() -> dict[str, str]:
    """Strictly parse AUTH_PASSWORD_HASHES_JSON (used for first-time seeding only)."""
    raw = os.getenv("AUTH_PASSWORD_HASHES_JSON", "").strip()
    if not raw:
        raise AuthConfigurationError("AUTH_PASSWORD_HASHES_JSON is not configured")
    try:
        values = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AuthConfigurationError("AUTH_PASSWORD_HASHES_JSON must be a JSON object") from exc
    if not isinstance(values, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in values.items()):
        raise AuthConfigurationError("AUTH_PASSWORD_HASHES_JSON must map email addresses to password hashes")
    return {email.strip().lower(): password_hash for email, password_hash in values.items()}


def seed_password_hashes() -> dict[str, str]:
    """Seed hashes from the environment, or {} when absent or malformed.

    The database is the source of truth: these values only fill
    app_user.password_hash while it is still NULL, so a missing or broken
    variable must never block logins of accounts that already have a DB hash.
    """
    try:
        return configured_password_hashes()
    except AuthConfigurationError as exc:
        if os.getenv("AUTH_PASSWORD_HASHES_JSON", "").strip():
            logger.warning("Ignoring AUTH_PASSWORD_HASHES_JSON: %s", exc)
        return {}


_DUMMY_HASH: str | None = None


def burn_password_check(password: str) -> None:
    """Spend the same PBKDF2 work as a real check so unknown emails are not revealed by timing."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    verify_password(password, _DUMMY_HASH)


NON_PRODUCTION_ENVS = frozenset({"development", "dev", "local", "test"})


def is_production() -> bool:
    """ENV defaults to production: only an explicit development value relaxes security."""
    return os.getenv("ENV", "production").strip().lower() not in NON_PRODUCTION_ENVS


def dev_auth_bypass_requested() -> bool:
    return os.getenv("DEV_AUTH_BYPASS", "0").strip() == "1"


def dev_auth_bypass_enabled() -> bool:
    return dev_auth_bypass_requested() and not is_production()


def check_startup_configuration() -> None:
    """Refuse to start when the development login bypass is switched on in production."""
    if dev_auth_bypass_requested():
        if is_production():
            raise RuntimeError("DEV_AUTH_BYPASS=1 is not allowed when ENV is production (set ENV=development)")
        logger.warning("DEV_AUTH_BYPASS is enabled (ENV=%s): every request acts as DEV_AUTH_USER_ID", os.getenv("ENV"))


def _fetch_active_user_by_id(user_id: int) -> tuple[AuthUser, int | None] | None:
    connection = connect()
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT user_id, role, email, full_name,
                       floor(extract(epoch FROM password_changed_at))::bigint AS password_changed_epoch
                FROM app_user WHERE user_id = %s AND status = 'ACTIVE'
                """,
                (user_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            changed = row.get("password_changed_epoch")
            user = AuthUser(int(row["user_id"]), row["role"], row["email"], row["full_name"])
            return user, None if changed is None else int(changed)
    finally:
        connection.close()


def get_current_user(request: Request) -> AuthUser:
    """Authenticate by signed token; the dev bypass is an explicit local-only setting."""
    if dev_auth_bypass_enabled():
        try:
            user_id = int(os.getenv("DEV_AUTH_USER_ID", "3"))
        except ValueError as exc:
            raise api_error(503, "AUTH_MISCONFIGURED", "Cấu hình DEV_AUTH_USER_ID phải là số nguyên.") from exc
        try:
            found = _fetch_active_user_by_id(user_id)
        except Exception as exc:
            raise api_error(503, "AUTH_STORE_UNAVAILABLE", "Không truy cập được dữ liệu tài khoản. Vui lòng thử lại sau.") from exc
        if found is None:
            raise api_error(401, "AUTH_INVALID", "Tài khoản phát triển không còn hoạt động.")
        return found[0]

    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise api_error(401, "AUTH_REQUIRED", "Cần đăng nhập để thực hiện thao tác này.")
    try:
        claims = decode_access_token(token)
    except AuthConfigurationError as exc:
        raise api_error(503, "AUTH_MISCONFIGURED", "Máy chủ chưa cấu hình xác thực đúng.", {"reason": str(exc)}) from exc
    except ValueError as exc:
        raise api_error(401, "AUTH_INVALID", "Phiên đăng nhập không hợp lệ hoặc đã hết hạn. Vui lòng đăng nhập lại.") from exc
    try:
        found = _fetch_active_user_by_id(claims["sub"])
    except Exception as exc:
        raise api_error(503, "AUTH_STORE_UNAVAILABLE", "Không truy cập được dữ liệu tài khoản. Vui lòng thử lại sau.") from exc
    if found is None or found[0].role != claims["role"]:
        raise api_error(401, "AUTH_INVALID", "Tài khoản đã bị khóa hoặc vai trò đã thay đổi. Vui lòng đăng nhập lại.")
    user, password_changed_epoch = found
    if password_changed_epoch is not None and int(claims["iat"]) < password_changed_epoch:
        raise api_error(401, "AUTH_INVALID", "Mật khẩu đã được đổi. Vui lòng đăng nhập lại.")
    return user


def require_roles(*roles: str):
    allowed = frozenset(roles)

    def dependency(user: AuthUser = Depends(get_current_user)) -> AuthUser:
        if user.role not in allowed:
            raise api_error(403, "FORBIDDEN", "Tài khoản này không có quyền thực hiện thao tác này.")
        return user

    return dependency
