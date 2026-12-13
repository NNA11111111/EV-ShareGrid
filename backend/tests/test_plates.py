"""Quy tắc biển số VN (ticket 14, EV-T06b): chuẩn hóa về một dạng, sai thì báo lỗi tiếng Việt."""

import pytest

from backend.plates import InvalidPlateError, normalize_plate


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("43A-123.45", "43A-123.45"),
        ("43a-123.45", "43A-123.45"),
        ("43A12345", "43A-123.45"),
        ("  43A - 123 . 45 ", "43A-123.45"),
        ("43A–123.45", "43A-123.45"),
        ("51LD-123.45", "51LD-123.45"),
        ("43A-1234", "43A-1234"),
        ("51A-10001", "51A-100.01"),
    ],
)
def test_car_plates_normalize_to_canonical_form(raw, expected):
    assert normalize_plate(raw, "CAR") == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("43-B1 123.45", "43-B1 123.45"),
        ("43B1-12345", "43-B1 123.45"),
        ("43b112345", "43-B1 123.45"),
        ("43 - B1   123.45", "43-B1 123.45"),
        ("29-AA 123.45", "29-AA 123.45"),
        ("43-K1 1234", "43-K1 1234"),
    ],
)
def test_motorbike_plates_normalize_to_canonical_form(raw, expected):
    assert normalize_plate(raw, "MOTORBIKE") == expected


@pytest.mark.parametrize(
    ("raw", "vehicle_type"),
    [
        ("", "CAR"),
        ("   ", "CAR"),
        (None, "CAR"),
        ("ABC", "CAR"),
        ("43A-123.456", "CAR"),
        ("43A-123", "CAR"),
        ("4A-123.45", "CAR"),
        ("00A-123.45", "CAR"),
        ("43ABC-123.45", "CAR"),
        ("43-B1 123.45", "CAR"),
        ("43A-123.45", "MOTORBIKE"),
        ("43-B1 123.456", "MOTORBIKE"),
        ("43A/123.45", "CAR"),
        ("43A-123.45" + "9" * 30, "CAR"),
    ],
)
def test_invalid_plates_raise_vietnamese_error(raw, vehicle_type):
    with pytest.raises(InvalidPlateError) as excinfo:
        normalize_plate(raw, vehicle_type)
    assert "Biển số" in str(excinfo.value)


def test_unknown_vehicle_type_accepts_either_format():
    assert normalize_plate("43A-123.45", None) == "43A-123.45"
    assert normalize_plate("43-B1 123.45", None) == "43-B1 123.45"
