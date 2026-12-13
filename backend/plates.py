"""Chuẩn hóa và kiểm biển số xe Việt Nam.

Dạng chuẩn lưu trong DB:
- Ô tô (CAR): ``43A-123.45`` (5 số) hoặc ``43A-1234`` (4 số, biển cũ); sê-ri 1–2 chữ cái.
- Xe máy (MOTORBIKE): ``43-B1 123.45`` hoặc ``43-B1 1234``; sê-ri chữ + chữ/số (B1, AA).

Đầu vào được bỏ khoảng trắng thừa, chữ thường, gạch ngang kiểu en/em dash. Khoảng trắng
quanh ``-``/``.`` bị bỏ; vị trí dấu phân cách vẫn phải đúng loại xe (``43A-123.45`` không
phải biển xe máy). Mã tỉnh 11–99.
"""
from __future__ import annotations

import re
from typing import Optional

_PROVINCE = r"(1[1-9]|[2-9]\d)"
_CAR = re.compile(rf"^{_PROVINCE}([A-Z]{{1,2}})[- ]?(?:(\d{{3}})\.?(\d{{2}})|(\d{{4}}))$")
_MOTORBIKE = re.compile(
    rf"^{_PROVINCE}[- ]?([A-Z][A-Z0-9])[- ]?(?:(\d{{3}})\.?(\d{{2}})|(\d{{4}}))$"
)

CAR_EXAMPLES = ("43A-123.45", "43A-1234")
MOTORBIKE_EXAMPLES = ("43-B1 123.45", "43-B1 1234")


class InvalidPlateError(ValueError):
    """Biển số trống hoặc sai định dạng theo loại xe; ``str()`` là thông báo tiếng Việt."""

    def __init__(self, message: str, vehicle_type: Optional[str]):
        super().__init__(message)
        self.vehicle_type = vehicle_type


def plate_examples(vehicle_type: Optional[str]) -> list[str]:
    if vehicle_type == "CAR":
        return [f"Ô tô: {' hoặc '.join(CAR_EXAMPLES)}"]
    if vehicle_type == "MOTORBIKE":
        return [f"Xe máy: {' hoặc '.join(MOTORBIKE_EXAMPLES)}"]
    return plate_examples("CAR") + plate_examples("MOTORBIKE")


def _clean(raw: str) -> str:
    text = raw.upper()
    text = re.sub(r"[‐-―−]", "-", text)
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s*([-.])\s*", r"\1", text)


def _format(match: re.Match, car: bool) -> str:
    province, series, head, tail, four = match.groups()
    number = f"{head}.{tail}" if head else four
    return f"{province}{series}-{number}" if car else f"{province}-{series} {number}"


def normalize_plate(raw: Optional[str], vehicle_type: Optional[str]) -> str:
    """Trả biển số dạng chuẩn cho ``vehicle_type`` (CAR/MOTORBIKE/None = thử cả hai)."""
    if raw is None or not raw.strip():
        raise InvalidPlateError("Biển số xe không được để trống.", vehicle_type)
    text = _clean(raw)
    if vehicle_type in (None, "CAR"):
        match = _CAR.match(text)
        if match:
            return _format(match, car=True)
    if vehicle_type in (None, "MOTORBIKE"):
        match = _MOTORBIKE.match(text)
        if match:
            return _format(match, car=False)
    label = {"CAR": "ô tô", "MOTORBIKE": "xe máy"}.get(vehicle_type or "", "xe")
    raise InvalidPlateError(
        f"Biển số {label} không hợp lệ. Ví dụ đúng: {'; '.join(plate_examples(vehicle_type))}.",
        vehicle_type,
    )
