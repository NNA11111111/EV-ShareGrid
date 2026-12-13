"""Hợp đồng lỗi API dùng chung: {"detail": {"code", "message", "details", "suggestions"}}.

Mọi lỗi do route tự ném phải theo hợp đồng này với message tiếng Việt; FE hiển thị
``detail.message``. Lỗi 422 do FastAPI tự sinh (validate body/query) giữ dạng danh sách.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.auth import AuthUser, get_current_user
from backend.errors import api_error
from backend.main import app


BACKEND_DIR = Path(__file__).resolve().parents[1]
UPPER_SNAKE = re.compile(r"^[A-Z][A-Z0-9_]*$")
VIETNAMESE = re.compile(r"[àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]", re.I)


def _assert_contract(response, status_code: int, code: str) -> dict:
    assert response.status_code == status_code, response.text
    detail = response.json()["detail"]
    assert set(detail) == {"code", "message", "details", "suggestions"}
    assert detail["code"] == code
    assert VIETNAMESE.search(detail["message"]), detail["message"]
    assert isinstance(detail["details"], dict)
    assert isinstance(detail["suggestions"], list)
    return detail


def test_api_error_builds_the_shared_contract():
    error = api_error(409, "VEHICLE_OVERLAP", "Xe đã có yêu cầu trùng giờ.", {"request_id": 7},
                      [{"type": "EDIT"}], headers={"Retry-After": "3"})

    assert error.status_code == 409
    assert error.detail == {
        "code": "VEHICLE_OVERLAP",
        "message": "Xe đã có yêu cầu trùng giờ.",
        "details": {"request_id": 7},
        "suggestions": [{"type": "EDIT"}],
    }
    assert error.headers == {"Retry-After": "3"}


def test_api_error_rejects_codes_that_are_not_upper_snake():
    with pytest.raises(ValueError):
        api_error(400, "not-a-code", "Lỗi.")


def _string_detail_calls() -> list[str]:
    """Các lời gọi HTTPException(detail=<chuỗi>) còn sót trong mã backend (không tính tests)."""
    offenders = []
    for path in sorted(BACKEND_DIR.rglob("*.py")):
        if "tests" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
            if name != "HTTPException":
                continue
            detail = next((kw.value for kw in node.keywords if kw.arg == "detail"), None)
            if detail is None and len(node.args) >= 2:
                detail = node.args[1]
            if isinstance(detail, ast.JoinedStr) or (
                isinstance(detail, ast.Constant) and isinstance(detail.value, str)
            ) or (isinstance(detail, ast.Call) and getattr(detail.func, "id", None) == "str") or (
                isinstance(detail, ast.Name) and detail.id == "duplicate"
            ):
                offenders.append(f"{path.relative_to(BACKEND_DIR)}:{node.lineno}")
    return offenders


def test_no_route_raises_a_plain_string_detail():
    assert _string_detail_calls() == []


def test_missing_bearer_token_uses_the_contract(monkeypatch):
    monkeypatch.delenv("DEV_AUTH_BYPASS", raising=False)
    response = TestClient(app).get("/api/v1/auth/me")

    _assert_contract(response, 401, "AUTH_REQUIRED")


def test_wrong_role_uses_the_contract():
    app.dependency_overrides[get_current_user] = lambda: AuthUser(1, "USER", "u@x.vn", "U")
    try:
        response = TestClient(app).get("/api/v1/admin/runs")
    finally:
        app.dependency_overrides.clear()

    _assert_contract(response, 403, "FORBIDDEN")


@pytest.mark.usefixtures("pg_database_url")
def test_unknown_notification_uses_the_contract():
    app.dependency_overrides[get_current_user] = lambda: AuthUser(3, "USER", "u@x.vn", "U")
    try:
        response = TestClient(app).patch("/api/v1/notifications/999999/read")
    finally:
        app.dependency_overrides.clear()

    _assert_contract(response, 404, "NOTIFICATION_NOT_FOUND")
