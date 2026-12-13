"""TariffBook: nguồn biểu giá duy nhất của backend (bảng ``tariff_window``).

Snapshot AI, ``GET /api/v1/tariffs``, giá từng slot ở ``GET /requests/{id}/schedule``
và PUT biểu giá của ADMIN đều đi qua module này, nên tiền điện hiển thị cho người
dùng luôn khớp với giá mà bộ lập lịch dùng.

Interface:
- ``timeline(cursor, cluster_id, start, end)`` → các khoảng giá liên tục phủ kín ``[start, end)``.
- ``price_at(cursor, cluster_id, instant)`` → khoảng giá chứa ``instant`` (band, giá, tariff_id).
- ``find(intervals, instant)`` → tra một thời điểm trong timeline đã nạp (không truy vấn lại).
- ``charge_now_power/charge_now_end/charge_now_cost`` → mốc "Sạc ngay" (reference_cost_vnd)
  dùng chung cho lịch của request và báo cáo tháng của HOST.
- ``validate(rows)`` → danh sách lỗi (tiếng Việt) của một bộ khung giá ADMIN gửi lên.
- ``default_cluster_id(cursor)`` / ``cluster_exists(cursor, cluster_id)``.

Chọn dòng cho một ngày: dòng đang hiệu lực (``valid_from ≤ ngày ≤ valid_to``), ưu tiên
loại ngày EVN (``MON_SAT`` thứ Hai–thứ Bảy, ``SUNDAY``), không có thì dùng
``WEEKDAY``/``WEEKEND`` cũ; trong loại ngày đó lấy bộ có ``valid_from`` mới nhất.
``HOLIDAY`` được lưu nhưng chưa có lịch ngày lễ nên chưa được chọn.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from decimal import Decimal
from typing import Any
from backend.clock import VN_TZ
from backend.money import dec, money


DAY_TYPES = ("MON_SAT", "SUNDAY", "HOLIDAY", "WEEKDAY", "WEEKEND")
BANDS = ("OFF_PEAK", "NORMAL", "PEAK")
MINUTES_PER_DAY = 24 * 60


class TariffUnavailableError(ValueError):
    """Biểu giá trong DB không phủ kín (hở/chồng) khoảng thời gian được hỏi."""


@dataclass(frozen=True)
class TariffInterval:
    start: datetime
    end: datetime
    band: str | None
    price_vnd_kwh: Decimal
    tariff_id: int | None = None

    def contains(self, instant: datetime) -> bool:
        return self.start <= instant < self.end


def _as_dict(cursor: Any, row: Any) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return dict(row)
    names = [column.name if hasattr(column, "name") else column[0] for column in cursor.description]
    return dict(zip(names, row, strict=True))


def _clock_minutes(value: time | str) -> int:
    """Phút kể từ 00:00; chuỗi "24:00" (TIME '24:00' của PostgreSQL) là 1440."""
    if isinstance(value, time):
        return value.hour * 60 + value.minute
    text = value.strip()
    if text.startswith("24:00"):
        return MINUTES_PER_DAY
    parsed = time.fromisoformat(text)
    return parsed.hour * 60 + parsed.minute


def _window_minutes(start: time | str, end: time | str) -> tuple[int, int]:
    start_min, end_min = _clock_minutes(start), _clock_minutes(end)
    if end_min <= start_min:  # TIME '00:00' làm giờ kết thúc nghĩa là nửa đêm hôm sau.
        end_min += MINUTES_PER_DAY
    return start_min, end_min


def _day_types_for(day: date) -> tuple[str, str]:
    evn = "MON_SAT" if day.weekday() < 6 else "SUNDAY"
    legacy = "WEEKDAY" if day.weekday() < 5 else "WEEKEND"
    return evn, legacy


def _rows_for_day(rows: Sequence[Mapping[str, Any]], day: date) -> list[Mapping[str, Any]]:
    active = [row for row in rows if row["valid_from"] <= day <= row["valid_to"]]
    for day_type in _day_types_for(day):
        candidates = [row for row in active if row["day_type"] == day_type]
        if candidates:
            newest = max(row["valid_from"] for row in candidates)
            return [row for row in candidates if row["valid_from"] == newest]
    return []


def _load_rows(cursor: Any, cluster_id: int, first_day: date, last_day: date) -> list[dict[str, Any]]:
    cursor.execute(
        """
        SELECT tariff_id, day_type, band, start_time::text AS start_time,
               end_time::text AS end_time, price_vnd_kwh, valid_from, valid_to
        FROM tariff_window
        WHERE cluster_id = %s
          AND day_type IN ('MON_SAT', 'SUNDAY', 'WEEKDAY', 'WEEKEND')
          AND valid_from <= %s::date
          AND valid_to >= %s::date
        ORDER BY valid_from, start_time, tariff_id
        """,
        (cluster_id, last_day, first_day),
    )
    return [_as_dict(cursor, row) for row in cursor.fetchall()]


def timeline(
    cursor: Any,
    cluster_id: int,
    start: datetime,
    end: datetime,
    *,
    tz: tzinfo = VN_TZ,
) -> list[TariffInterval]:
    """Các khoảng giá liên tục phủ kín ``[start, end)``; khung giờ tính theo ``tz`` của cụm.

    Mốc của các khoảng trả về được biểu diễn theo ``tz``.
    """
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("start and end must include a timezone")
    if end <= start:
        raise ValueError("end must be after start")
    start, end = start.astimezone(tz), end.astimezone(tz)
    end_local = end
    # Khung bắt đầu từ hôm trước có thể kéo qua nửa đêm (ví dụ 22:00–00:00 lưu là TIME '00:00').
    first_day = start.date() - timedelta(days=1)
    rows = _load_rows(cursor, cluster_id, first_day, end_local.date())

    intervals: list[TariffInterval] = []
    day = first_day
    while day <= end_local.date():
        midnight = datetime.combine(day, time.min, tz)
        for row in _rows_for_day(rows, day):
            start_min, end_min = _window_minutes(row["start_time"], row["end_time"])
            window_start = midnight + timedelta(minutes=start_min)
            window_end = midnight + timedelta(minutes=end_min)
            clipped_start, clipped_end = max(start, window_start), min(end, window_end)
            if clipped_start < clipped_end:
                intervals.append(TariffInterval(
                    start=clipped_start,
                    end=clipped_end,
                    band=row.get("band"),
                    price_vnd_kwh=dec(row["price_vnd_kwh"]),
                    tariff_id=row.get("tariff_id"),
                ))
        day += timedelta(days=1)

    intervals.sort(key=lambda item: item.start)
    covered_until = start
    for interval in intervals:
        if interval.start != covered_until:
            issue = "chồng" if interval.start < covered_until else "hở"
            raise TariffUnavailableError(
                f"Biểu giá cụm {cluster_id} bị {issue} tại {covered_until.isoformat()}"
            )
        covered_until = interval.end
    if covered_until != end:
        raise TariffUnavailableError(
            f"Biểu giá cụm {cluster_id} không phủ tới {end.isoformat()}"
        )
    return intervals


def find(intervals: Iterable[TariffInterval], instant: datetime) -> TariffInterval:
    for interval in intervals:
        if interval.contains(instant):
            return interval
    raise TariffUnavailableError(f"Không có giá điện cho thời điểm {instant.isoformat()}")


def charge_now_power(port_max_kw: Any, vehicle_max_kw: Any) -> float:
    """Công suất mốc "Sạc ngay": min(cổng được gán, xe); 0 khi thiếu một trong hai."""
    return min(float(port_max_kw or 0.0), float(vehicle_max_kw or 0.0))


def charge_now_end(arrival: datetime, power_kw: float, energy_kwh: float) -> datetime:
    """Thời điểm kết thúc nếu sạc liên tục ``power_kw`` từ ``arrival`` tới đủ ``energy_kwh``."""
    if power_kw <= 0:
        return arrival
    return arrival + timedelta(hours=max(0.0, energy_kwh) / power_kw)


_MICROS_PER_HOUR = Decimal(3_600_000_000)


def charge_now_cost(
    intervals: Iterable[TariffInterval], arrival: datetime, power_kw: float, energy_kwh: float,
) -> Decimal | None:
    """Tiền điện mốc "Sạc ngay" (reference_cost_vnd, Decimal làm tròn 0,01 đồng): sạc liên tục
    từ ``arrival`` với ``power_kw`` tới khi đủ ``energy_kwh``, tính theo timeline đã nạp (phải
    phủ tới ``charge_now_end``). Không có công suất → ``None`` (không có mốc so sánh)."""
    if power_kw <= 0:
        return None
    end = charge_now_end(arrival, power_kw, energy_kwh)
    power = dec(power_kw)
    cost = Decimal(0)
    for interval in intervals:
        overlap_start, overlap_end = max(arrival, interval.start), min(end, interval.end)
        if overlap_start < overlap_end:
            micros = (overlap_end - overlap_start) // timedelta(microseconds=1)
            cost += power * Decimal(micros) / _MICROS_PER_HOUR * interval.price_vnd_kwh
    return money(cost)


def price_at(cursor: Any, cluster_id: int, instant: datetime, *, tz: tzinfo = VN_TZ) -> TariffInterval:
    """Khoảng giá (band, giá, tariff_id) chứa ``instant``; start/end bị cắt quanh thời điểm đó."""
    return timeline(cursor, cluster_id, instant, instant + timedelta(minutes=1), tz=tz)[0]


def validate(rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """Lỗi của một bộ biểu giá cho mọi loại ngày: phủ kín 24 giờ, không chồng, không hở."""
    errors: list[str] = []
    grouped: dict[str, list[tuple[int, int]]] = {}
    for index, row in enumerate(rows):
        day_type, band = row.get("day_type"), row.get("band")
        if day_type not in DAY_TYPES:
            errors.append(f"Dòng {index + 1}: loại ngày {day_type!r} không hợp lệ")
            continue
        if band not in BANDS:
            errors.append(f"Dòng {index + 1}: khung giá {band!r} không hợp lệ")
        price = row.get("price_vnd_kwh")
        if price is None or float(price) < 0:
            errors.append(f"Dòng {index + 1}: giá điện phải không âm")
        try:
            start_min = _clock_minutes(row["start_time"])
            end_min = _clock_minutes(row["end_time"])
        except (KeyError, ValueError):
            errors.append(f"Dòng {index + 1}: giờ phải có dạng HH:MM")
            continue
        if end_min <= start_min:
            errors.append(f"{day_type}: giờ kết thúc phải sau giờ bắt đầu ({row['start_time']})")
            continue
        grouped.setdefault(day_type, []).append((start_min, end_min))

    present = set(grouped)
    if not ({"MON_SAT", "SUNDAY"} <= present or {"WEEKDAY", "WEEKEND"} <= present):
        errors.append("Biểu giá phải có đủ MON_SAT và SUNDAY (hoặc WEEKDAY và WEEKEND)")
    for day_type in DAY_TYPES:
        cursor_min = 0
        for start_min, end_min in sorted(grouped.get(day_type, [])):
            if start_min != cursor_min:
                issue = "chồng" if start_min < cursor_min else "hở"
                errors.append(f"{day_type}: biểu giá bị {issue} tại {_format_clock(cursor_min)}")
            cursor_min = max(cursor_min, end_min)
        if day_type in grouped and cursor_min != MINUTES_PER_DAY:
            errors.append(f"{day_type}: biểu giá phải phủ tới 24:00")
    return errors


def _format_clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def default_cluster_id(cursor: Any) -> int | None:
    """Cụm ACTIVE có id nhỏ nhất (dùng khi app không nói rõ cụm)."""
    cursor.execute(
        "SELECT cluster_id FROM grid_cluster WHERE status = 'ACTIVE' ORDER BY cluster_id LIMIT 1"
    )
    row = cursor.fetchone()
    return None if row is None else int(_as_dict(cursor, row)["cluster_id"])


def cluster_exists(cursor: Any, cluster_id: int) -> bool:
    cursor.execute("SELECT 1 AS found FROM grid_cluster WHERE cluster_id = %s", (cluster_id,))
    return cursor.fetchone() is not None
