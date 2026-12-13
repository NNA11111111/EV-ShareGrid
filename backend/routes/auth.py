"""Login and authenticated profile endpoints."""

from __future__ import annotations

import math
from collections import OrderedDict
from threading import Lock
from time import monotonic, time
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, field_validator

from backend.auth import (
    AuthConfigurationError,
    AuthUser,
    burn_password_check,
    create_access_token,
    dev_auth_bypass_enabled,
    hash_password,
    DEMO_EMAILS,
    require_roles,
    seed_password_hashes,
    verify_password,
)
from backend.db import connect, dict_cursor
from backend.errors import api_error


PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128
PASSWORD_POLICY_MESSAGE = f"Mật khẩu cần từ {PASSWORD_MIN_LENGTH} đến {PASSWORD_MAX_LENGTH} ký tự."
NEW_PASSWORD_POLICY_MESSAGE = f"Mật khẩu mới cần từ {PASSWORD_MIN_LENGTH} đến {PASSWORD_MAX_LENGTH} ký tự."


class AuthRoute(APIRoute):
    """Omit submitted credentials from validation responses, including malformed bodies."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                errors = [
                    {key: value for key, value in error.items() if key in ("type", "loc", "msg")}
                    for error in exc.errors()
                ]
                if request.url.path.endswith("/register"):
                    messages = {
                        "email": "Địa chỉ email không hợp lệ (tối đa 100 ký tự).",
                        "password": PASSWORD_POLICY_MESSAGE,
                        "full_name": "Họ tên cần từ 1 đến 100 ký tự.",
                        "phone": "Số điện thoại tối đa 20 ký tự.",
                    }
                    for error in errors:
                        error["msg"] = messages.get(error["loc"][-1], "Thông tin đăng ký không hợp lệ.")
                elif request.url.path.endswith("/change-password"):
                    messages = {
                        "current_password": "Vui lòng nhập mật khẩu hiện tại.",
                        "new_password": NEW_PASSWORD_POLICY_MESSAGE,
                    }
                    for error in errors:
                        error["msg"] = messages.get(error["loc"][-1], "Thông tin mật khẩu không hợp lệ.")
                elif request.url.path.endswith("/me") and request.method == "PATCH":
                    messages = {
                        "full_name": "Họ tên cần từ 1 đến 100 ký tự.",
                        "phone": "Số điện thoại tối đa 20 ký tự.",
                    }
                    for error in errors:
                        error["msg"] = messages.get(error["loc"][-1], "Thông tin cập nhật không hợp lệ.")
                raise HTTPException(422, detail=errors) from None

        return handle


router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"], route_class=AuthRoute)

EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class FixedWindowLimiter:
    """In-process fixed-window counter per key (per backend process, not shared across replicas)."""

    def __init__(self, limit: int, window: int = 60, max_keys: int = 10_000):
        self.limit = limit
        self.window = window
        self.max_keys = max_keys
        self._buckets: OrderedDict[str, tuple[float, int]] = OrderedDict()
        self._lock = Lock()

    def hit(self, key: str) -> None:
        with self._lock:
            now = monotonic()
            while self._buckets and next(iter(self._buckets.values()))[0] <= now:
                self._buckets.popitem(last=False)
            until, count = self._buckets.get(key, (now + self.window, 0))
            if count >= self.limit or (key not in self._buckets and len(self._buckets) >= self.max_keys):
                raise api_error(429, "TOO_MANY_ATTEMPTS", "Quá nhiều lần thử. Vui lòng thử lại sau.",
                                headers={"Retry-After": str(max(1, math.ceil(until - now)))})
            self._buckets[key] = (until, count + 1)

    def forget(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


LOGIN_PER_ACCOUNT = FixedWindowLimiter(20)
LOGIN_PER_IP = FixedWindowLimiter(1000)
REGISTER_PER_IP = FixedWindowLimiter(200)


def reset_rate_limits() -> None:
    for limiter in (LOGIN_PER_ACCOUNT, LOGIN_PER_IP, REGISTER_PER_IP):
        limiter.reset()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def limit_register(request: Request):
    REGISTER_PER_IP.hit(client_ip(request))


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=100)
    password: str = Field(default="", max_length=1024)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("A valid email address is required")
        return normalized


class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=100)
    password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH, repr=False)
    phone: str | None = Field(default=None, max_length=20)

    @field_validator("email", "full_name", "phone", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return LoginRequest.validate_email(value)


class UpdateProfileRequest(BaseModel):
    full_name: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=20)

    @field_validator("full_name", "phone", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value: str | None) -> str | None:
        if value is not None and len(value) < 1:
            raise ValueError("Họ tên cần có ít nhất 1 ký tự.")
        return value


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)
    new_password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH, repr=False)


@router.post("/login")
def login(body: LoginRequest, request: Request):
    ip = client_ip(request)
    account_key = f"{body.email}|{ip}"
    LOGIN_PER_ACCOUNT.hit(account_key)
    LOGIN_PER_IP.hit(ip)
    connection = None
    try:
        connection = connect()
        with connection, dict_cursor(connection) as cursor:
            cursor.execute(
                "SELECT user_id, role, email, full_name, password_hash FROM app_user WHERE lower(email) = %s AND status = 'ACTIVE'",
                (body.email,),
            )
            row = cursor.fetchone()
            if row is None:
                burn_password_check(body.password)
                raise api_error(401, "INVALID_CREDENTIALS", "Email hoặc mật khẩu không đúng.")

            # app_user.password_hash is the source of truth; the environment only seeds it once.
            password_hash = row.get("password_hash")
            seeded = password_hash is None
            if seeded:
                password_hash = seed_password_hashes().get(body.email)
            dev_demo = body.email in DEMO_EMAILS and dev_auth_bypass_enabled()
            if not dev_demo:
                if not password_hash:
                    burn_password_check(body.password)
                    raise api_error(401, "INVALID_CREDENTIALS", "Email hoặc mật khẩu không đúng.")
                if not verify_password(body.password, password_hash):
                    raise api_error(401, "INVALID_CREDENTIALS", "Email hoặc mật khẩu không đúng.")
            if seeded and password_hash:
                cursor.execute(
                    "UPDATE app_user SET password_hash = %s WHERE user_id = %s AND password_hash IS NULL",
                    (password_hash, row["user_id"]),
                )
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "AUTH_STORE_UNAVAILABLE", "Không truy cập được dữ liệu tài khoản. Vui lòng thử lại sau.") from exc
    finally:
        if connection is not None:
            connection.close()
    LOGIN_PER_ACCOUNT.forget(account_key)
    return session_response(row)


def session_response(row, *, now: int | None = None):
    user = AuthUser(int(row["user_id"]), row["role"], row["email"], row["full_name"])
    try:
        access_token, expires_in = create_access_token(user, now=now)
    except AuthConfigurationError as exc:
        raise api_error(503, "AUTH_MISCONFIGURED", "Máy chủ chưa cấu hình xác thực đúng.", {"reason": str(exc)}) from exc
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": {
            "user_id": user.user_id,
            "role": user.role,
            "email": user.email,
            "full_name": user.full_name,
        },
    }


@router.post("/register", dependencies=[Depends(limit_register)])
def register(body: RegisterRequest):
    duplicate = "Email này đã được sử dụng."
    if body.email in DEMO_EMAILS:
        raise api_error(409, "EMAIL_TAKEN", duplicate)
    if body.email in seed_password_hashes():
        raise api_error(409, "EMAIL_TAKEN", duplicate)

    # Always insert normalized email. The unique constraint arbitrates concurrent inserts.
    # The lower(email) check also respects older records stored with mixed case.
    encoded = hash_password(body.password)
    connection = None
    try:
        connection = connect()
        with connection, dict_cursor(connection) as cursor:
            cursor.execute(
                """
                INSERT INTO app_user (role, full_name, email, phone, password_hash)
                SELECT 'USER', %s, %s, %s, %s
                WHERE NOT EXISTS (SELECT 1 FROM app_user WHERE lower(email) = %s)
                ON CONFLICT (email) DO NOTHING
                RETURNING user_id, role, email, full_name
                """,
                (body.full_name, body.email, body.phone, encoded, body.email),
            )
            row = cursor.fetchone()
            if row is None:
                raise api_error(409, "EMAIL_TAKEN", duplicate)
            return session_response(row)
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Chưa thể tạo tài khoản. Vui lòng thử lại sau.") from exc
    finally:
        if connection is not None:
            connection.close()


@router.get("/me")
def get_me(user: AuthUser = Depends(require_roles("USER", "HOST", "ADMIN"))):
    connection = None
    try:
        connection = connect()
        with dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT v.vehicle_id, v.model_id, v.plate_number, v.nickname,
                       v.default_soc_target, v.is_default, vm.brand, vm.model_name,
                       vm.connector_type, vm.battery_kwh, vm.max_kw
                FROM vehicle v
                JOIN vehicle_model vm ON vm.model_id = v.model_id
                WHERE v.user_id = %s AND v.archived_at IS NULL
                ORDER BY v.is_default DESC, v.vehicle_id
                """,
                (user.user_id,),
            )
            vehicles = cursor.fetchall()
            cursor.execute(
                "SELECT phone, full_name, email, role FROM app_user WHERE user_id = %s",
                (user.user_id,),
            )
            user_row = cursor.fetchone()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tải được danh sách xe của tài khoản.") from exc
    finally:
        if connection is not None:
            connection.close()
    return {
        "user_id": user.user_id,
        "role": (user_row and user_row.get("role")) or user.role,
        "email": (user_row and user_row.get("email")) or user.email,
        "full_name": (user_row and user_row.get("full_name")) or user.full_name,
        "phone": user_row.get("phone") if user_row else None,
        "vehicles": vehicles,
    }


@router.patch("/me")
def update_profile(
    body: UpdateProfileRequest,
    user: AuthUser = Depends(require_roles("USER", "HOST", "ADMIN")),
):
    updates = []
    params = []
    if body.full_name is not None:
        updates.append("full_name = %s")
        params.append(body.full_name)
    if body.phone is not None:
        updates.append("phone = %s")
        params.append(body.phone or None)

    connection = None
    try:
        connection = connect()
        with connection, dict_cursor(connection) as cursor:
            if updates:
                params.append(user.user_id)
                cursor.execute(
                    f"UPDATE app_user SET {', '.join(updates)} WHERE user_id = %s RETURNING user_id, role, email, full_name, phone",
                    params,
                )
                updated_user = cursor.fetchone()
            else:
                cursor.execute(
                    "SELECT user_id, role, email, full_name, phone FROM app_user WHERE user_id = %s",
                    (user.user_id,),
                )
                updated_user = cursor.fetchone()

            cursor.execute(
                """
                SELECT v.vehicle_id, v.model_id, v.plate_number, v.nickname,
                       v.default_soc_target, v.is_default, vm.brand, vm.model_name,
                       vm.connector_type, vm.battery_kwh, vm.max_kw
                FROM vehicle v
                JOIN vehicle_model vm ON vm.model_id = v.model_id
                WHERE v.user_id = %s AND v.archived_at IS NULL
                ORDER BY v.is_default DESC, v.vehicle_id
                """,
                (user.user_id,),
            )
            vehicles = cursor.fetchall()
    except Exception as exc:
        raise api_error(500, "ACCOUNT_UPDATE_FAILED", "Không thể cập nhật thông tin tài khoản.") from exc
    finally:
        if connection is not None:
            connection.close()

    full_name = (updated_user and updated_user.get("full_name")) or user.full_name
    email = (updated_user and updated_user.get("email")) or user.email
    role = (updated_user and updated_user.get("role")) or user.role
    phone = updated_user.get("phone") if updated_user else None

    return {
        "user_id": user.user_id,
        "role": role,
        "email": email,
        "full_name": full_name,
        "phone": phone,
        "vehicles": vehicles,
    }


@router.post("/change-password")
def change_password(
    body: ChangePasswordRequest,
    user: AuthUser = Depends(require_roles("USER", "HOST", "ADMIN")),
):
    connection = None
    try:
        connection = connect()
        with connection, dict_cursor(connection) as cursor:
            cursor.execute(
                "SELECT user_id, role, email, full_name, password_hash FROM app_user WHERE user_id = %s",
                (user.user_id,),
            )
            row = cursor.fetchone()
            if not row:
                raise api_error(404, "USER_NOT_FOUND", "Không tìm thấy tài khoản người dùng.")

            current_hash = row.get("password_hash")
            if not current_hash or not verify_password(body.current_password, current_hash):
                raise api_error(400, "WRONG_PASSWORD", "Mật khẩu hiện tại không chính xác.")

            new_hash = hash_password(body.new_password)
            changed_at = int(time())
            cursor.execute(
                "UPDATE app_user SET password_hash = %s, password_changed_at = to_timestamp(%s) WHERE user_id = %s",
                (new_hash, changed_at, user.user_id),
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(500, "PASSWORD_CHANGE_FAILED", "Không thể đổi mật khẩu. Vui lòng thử lại sau.") from exc
    finally:
        if connection is not None:
            connection.close()

    return {"message": "Đổi mật khẩu thành công.", **session_response(row, now=changed_at)}
