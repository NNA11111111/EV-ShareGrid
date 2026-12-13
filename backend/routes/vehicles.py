"""Vehicles CRUD router for EV ShareGrid.

- Biển số chuẩn hóa theo loại xe của mẫu (backend/plates.py); sai → 422 INVALID_LICENSE_PLATE.
- Xóa xe = lưu trữ (``archived_at``), giữ nguyên lịch sử charging_request; xe đã lưu trữ
  không còn hiện ở Garage và coi như không tồn tại với PATCH/DELETE/đặt lịch.
- Xe còn request active thì không được xóa hay đổi mẫu xe (snapshot pin/đầu nối) → 409.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

try:
    from backend.auth import AuthUser, require_roles
    from backend.db import connect, dict_cursor
    from backend.errors import api_error
    from backend.plates import InvalidPlateError, normalize_plate, plate_examples
except ModuleNotFoundError:
    from auth import AuthUser, require_roles
    from db import connect, dict_cursor
    from errors import api_error
    from plates import InvalidPlateError, normalize_plate, plate_examples

router = APIRouter(prefix="/api/v1/vehicles", tags=["Vehicles"])

ACTIVE_REQUEST_STATUSES = ("PENDING", "SCHEDULED", "CONFIRMED", "CHARGING")

_VEHICLE_SELECT = """
    SELECT v.vehicle_id, v.model_id, v.plate_number, v.plate_number AS license_plate,
           v.nickname, v.default_soc_target, v.is_default,
           vm.brand, vm.model_name, vm.vehicle_type, vm.connector_type,
           vm.battery_kwh, vm.max_kw
    FROM vehicle v
    JOIN vehicle_model vm ON vm.model_id = v.model_id
"""


class VehicleCreateSchema(BaseModel):
    model_id: int
    license_plate: Optional[str] = None
    plate_number: Optional[str] = None
    nickname: Optional[str] = None
    default_soc_target: Optional[float] = Field(default=80.0, ge=10, le=100)
    is_default: Optional[bool] = False

    @property
    def raw_plate(self) -> Optional[str]:
        return self.license_plate or self.plate_number


class VehicleUpdateSchema(BaseModel):
    model_id: Optional[int] = None
    license_plate: Optional[str] = None
    plate_number: Optional[str] = None
    nickname: Optional[str] = None
    default_soc_target: Optional[float] = Field(default=None, ge=10, le=100)
    is_default: Optional[bool] = None

    @property
    def raw_plate(self) -> Optional[str]:
        return self.license_plate if self.license_plate is not None else self.plate_number


def _plate_or_422(raw: Optional[str], vehicle_type: Optional[str]) -> str:
    try:
        return normalize_plate(raw, vehicle_type)
    except InvalidPlateError as err:
        raise api_error(
            422,
            "INVALID_LICENSE_PLATE",
            str(err),
            {"plate_number": (raw or "")[:50], "vehicle_type": vehicle_type},
            plate_examples(vehicle_type),
        ) from err


def _duplicate_plate_or_none(exc: Exception, plate: Optional[str]) -> Optional[HTTPException]:
    if getattr(exc, "pgcode", None) != "23505":
        return None
    constraint = getattr(getattr(exc, "diag", None), "constraint_name", None) or ""
    if "plate" not in constraint:
        return None
    return api_error(
        409,
        "PLATE_ALREADY_REGISTERED",
        f"Biển số xe '{plate}' đã được đăng ký trên hệ thống.",
        {"plate_number": plate},
        ["Kiểm tra lại biển số hoặc xóa xe cũ trong Garage trước khi đăng ký lại."],
    )


def _vehicle_type(cursor, model_id: int) -> Optional[str]:
    cursor.execute("SELECT vehicle_type FROM vehicle_model WHERE model_id = %s;", (model_id,))
    row = cursor.fetchone()
    if not row:
        raise api_error(400, "VEHICLE_MODEL_NOT_FOUND", "Mẫu xe không tồn tại trên hệ thống.")
    return row["vehicle_type"]


def _lock_own_vehicle(cursor, vehicle_id: int, user_id: int) -> dict[str, Any]:
    """Khóa dòng xe chưa lưu trữ của user (cùng khóa POST /requests dùng) hoặc 404."""
    cursor.execute(
        """
        SELECT v.vehicle_id, v.model_id, v.plate_number, v.is_default, vm.vehicle_type
        FROM vehicle v
        JOIN vehicle_model vm ON vm.model_id = v.model_id
        WHERE v.vehicle_id = %s AND v.user_id = %s AND v.archived_at IS NULL
        FOR UPDATE OF v;
        """,
        (vehicle_id, user_id),
    )
    existing = cursor.fetchone()
    if not existing:
        raise api_error(404, "VEHICLE_NOT_FOUND", "Không tìm thấy xe.")
    return existing


def _reject_if_active_request(cursor, vehicle_id: int, action: str) -> None:
    cursor.execute(
        """
        SELECT request_id, status FROM charging_request
        WHERE vehicle_id = %s AND status = ANY(%s)
        ORDER BY request_id
        LIMIT 1;
        """,
        (vehicle_id, list(ACTIVE_REQUEST_STATUSES)),
    )
    active = cursor.fetchone()
    if active:
        raise api_error(
            409,
            "VEHICLE_HAS_ACTIVE_REQUEST",
            f"Không thể {action} khi xe còn yêu cầu sạc đang hoạt động "
            f"(request {active['request_id']}, trạng thái {active['status']}).",
            {"request_id": active["request_id"], "request_status": active["status"]},
            ["Hủy hoặc chờ yêu cầu sạc kết thúc rồi thử lại."],
        )


def _open_connection():
    try:
        return connect()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Cơ sở dữ liệu không khả dụng. Vui lòng thử lại sau.") from exc


@router.get("")
@router.get("/")
def get_user_vehicles(user: AuthUser = Depends(require_roles("USER"))):
    """Lấy danh sách xe (chưa lưu trữ) của user kèm thông tin mẫu xe."""
    connection = _open_connection()
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                _VEHICLE_SELECT
                + """
                WHERE v.user_id = %s AND v.archived_at IS NULL
                ORDER BY v.is_default DESC, v.vehicle_id ASC;
                """,
                (user.user_id,),
            )
            rows = cursor.fetchall()
            return {"status": "success", "count": len(rows), "data": rows}
    finally:
        connection.close()


@router.post("", status_code=status.HTTP_201_CREATED)
@router.post("/", status_code=status.HTTP_201_CREATED)
def create_vehicle(
    payload: VehicleCreateSchema,
    user: AuthUser = Depends(require_roles("USER")),
):
    """Đăng ký xe mới cho user."""
    plate: Optional[str] = None
    connection = _open_connection()
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                plate = _plate_or_422(payload.raw_plate, _vehicle_type(cursor, payload.model_id))

                cursor.execute(
                    "SELECT COUNT(*) AS count FROM vehicle WHERE user_id = %s AND archived_at IS NULL;",
                    (user.user_id,),
                )
                count_res = cursor.fetchone()
                existing_count = count_res["count"] if count_res else 0
                make_default = bool(payload.is_default) or existing_count == 0

                if make_default:
                    cursor.execute(
                        "UPDATE vehicle SET is_default = FALSE WHERE user_id = %s;",
                        (user.user_id,),
                    )

                cursor.execute(
                    """
                    INSERT INTO vehicle (user_id, model_id, plate_number, nickname, default_soc_target, is_default)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING vehicle_id;
                    """,
                    (
                        user.user_id,
                        payload.model_id,
                        plate,
                        payload.nickname or None,
                        payload.default_soc_target or 80.0,
                        make_default,
                    ),
                )
                vehicle_id = cursor.fetchone()["vehicle_id"]
                cursor.execute(_VEHICLE_SELECT + " WHERE v.vehicle_id = %s;", (vehicle_id,))
                return {"status": "success", "data": cursor.fetchone()}
    except HTTPException:
        raise
    except Exception as exc:
        duplicate = _duplicate_plate_or_none(exc, plate)
        if duplicate:
            raise duplicate from exc
        raise api_error(500, "VEHICLE_CREATE_FAILED", "Không thể tạo xe mới.") from exc
    finally:
        connection.close()


@router.patch("/{vehicle_id}")
def update_vehicle(
    vehicle_id: int,
    payload: VehicleUpdateSchema,
    user: AuthUser = Depends(require_roles("USER")),
):
    """Cập nhật thông tin xe hoặc đặt làm xe mặc định."""
    plate: Optional[str] = None
    connection = _open_connection()
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                existing = _lock_own_vehicle(cursor, vehicle_id, user.user_id)

                vehicle_type = existing["vehicle_type"]
                model_changes = payload.model_id is not None and payload.model_id != existing["model_id"]
                if model_changes:
                    vehicle_type = _vehicle_type(cursor, payload.model_id)
                    # Request active giữ snapshot pin/đầu nối của mẫu cũ (NEW-T19).
                    _reject_if_active_request(cursor, vehicle_id, "đổi mẫu xe")

                if payload.raw_plate is not None:
                    plate = _plate_or_422(payload.raw_plate, vehicle_type)
                elif vehicle_type != existing["vehicle_type"]:
                    plate = _plate_or_422(existing["plate_number"], vehicle_type)

                if payload.is_default is True:
                    cursor.execute(
                        "UPDATE vehicle SET is_default = FALSE WHERE user_id = %s;",
                        (user.user_id,),
                    )

                updates = []
                params: list[Any] = []
                if model_changes:
                    updates.append("model_id = %s")
                    params.append(payload.model_id)
                if plate is not None:
                    updates.append("plate_number = %s")
                    params.append(plate)
                if payload.nickname is not None:
                    updates.append("nickname = %s")
                    params.append(payload.nickname)
                if payload.default_soc_target is not None:
                    updates.append("default_soc_target = %s")
                    params.append(payload.default_soc_target)
                if payload.is_default is not None:
                    updates.append("is_default = %s")
                    params.append(payload.is_default)

                if updates:
                    params.extend([vehicle_id, user.user_id])
                    cursor.execute(
                        f"UPDATE vehicle SET {', '.join(updates)} WHERE vehicle_id = %s AND user_id = %s;",
                        params,
                    )

                cursor.execute(_VEHICLE_SELECT + " WHERE v.vehicle_id = %s;", (vehicle_id,))
                return {"status": "success", "data": cursor.fetchone()}
    except HTTPException:
        raise
    except Exception as exc:
        duplicate = _duplicate_plate_or_none(exc, plate)
        if duplicate:
            raise duplicate from exc
        raise api_error(500, "VEHICLE_UPDATE_FAILED", "Không thể cập nhật xe.") from exc
    finally:
        connection.close()


@router.delete("/{vehicle_id}")
def delete_vehicle(
    vehicle_id: int,
    user: AuthUser = Depends(require_roles("USER")),
):
    """Xóa xe = lưu trữ; chặn khi xe còn request PENDING/SCHEDULED/CONFIRMED/CHARGING."""
    connection = _open_connection()
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                existing = _lock_own_vehicle(cursor, vehicle_id, user.user_id)
                _reject_if_active_request(cursor, vehicle_id, "xóa xe")

                cursor.execute(
                    """
                    UPDATE vehicle SET archived_at = now(), is_default = FALSE
                    WHERE vehicle_id = %s AND user_id = %s;
                    """,
                    (vehicle_id, user.user_id),
                )

                # Nếu xe bị xóa là mặc định, chuyển mặc định sang xe còn lại (nếu có)
                if existing["is_default"]:
                    cursor.execute(
                        """
                        UPDATE vehicle SET is_default = TRUE
                        WHERE vehicle_id = (
                            SELECT vehicle_id FROM vehicle
                            WHERE user_id = %s AND archived_at IS NULL
                            ORDER BY vehicle_id ASC
                            LIMIT 1
                        );
                        """,
                        (user.user_id,),
                    )

                return {
                    "status": "success",
                    "message": "Đã xóa xe thành công",
                }
    except HTTPException:
        raise
    except Exception as exc:
        raise api_error(500, "VEHICLE_DELETE_FAILED", "Không thể xóa xe.") from exc
    finally:
        connection.close()
