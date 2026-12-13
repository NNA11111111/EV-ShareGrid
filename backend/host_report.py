"""Báo cáo tháng của HOST cho một trạm (ticket 18, EV-T12b). Chỉ đọc.

Phạm vi: request của trạm có ``arrival_time`` trong tháng (giờ Asia/Ho_Chi_Minh,
``[ngày 1 00:00, ngày 1 tháng sau 00:00)``).

- Điện năng và tiền điện: chỉ request DONE, cộng các phiên ``charging_session``. Không có
  telemetry nên phiên do simulator ghi (``is_simulated``) được đếm riêng và gắn nhãn "Mô phỏng".
- Tiền theo lịch = Σ ``cost_energy_vnd`` của phiên. Mốc "Sạc ngay" dùng đúng cách tính
  ``reference_cost_vnd`` của lịch request (``tariff_book.charge_now_*``) với lượng điện đã nạp.
- Đỉnh kW: tổng ``power_kw`` của lịch active ở các cổng của trạm theo từng slot 15 phút
  trong tháng (giá trị theo lịch, không phải đo được), so với ``station_power_kw``.
- Đúng hạn: request DONE có shortfall ≤ 0,005 kWh và phiên cuối kết thúc trước giờ rời.
- Phí dịch vụ: chưa tính (chưa chốt theo phiên hay theo kWh) → ``null`` kèm ghi chú.

Interface: ``monthly(cursor, station_id, owner_id, month)`` → dict (hoặc ``None`` nếu trạm
không thuộc HOST); ``to_csv(report)`` → chuỗi CSV có header tiếng Việt.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from decimal import Decimal
from typing import Any

from backend import schedule_scope, tariff_book
from backend.money import dec, money
from backend.clock import SLOT, VN_TZ, vn_iso


SHORTFALL_TOLERANCE_KWH = 0.005
OPEN_STATUSES = ("PENDING", "SCHEDULED", "CONFIRMED", "CHARGING")
SERVICE_FEE_NOTE = "Chưa tính phí dịch vụ vì chưa chốt cách thu (theo phiên hay theo kWh)."
SIMULATED_NOTE = "Mô phỏng: điện năng ước tính theo lịch đã chốt, chưa có số đo từ trạm."
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def month_bounds(month: str) -> tuple[datetime, datetime]:
    """``"2026-11"`` → (2026-11-01 00:00+07:00, 2026-12-01 00:00+07:00)."""
    year, number = (int(part) for part in month.split("-"))
    start = datetime(year, number, 1, tzinfo=VN_TZ)
    end = datetime(year + 1, 1, 1, tzinfo=VN_TZ) if number == 12 else datetime(year, number + 1, 1, tzinfo=VN_TZ)
    return start, end


def _rate(part: int, whole: int) -> float | None:
    return None if whole == 0 else round(part / whole, 4)


def _station(cursor: Any, station_id: int, owner_id: int) -> dict[str, Any] | None:
    cursor.execute(
        "SELECT station_id, cluster_id, name, station_power_kw FROM charging_station "
        "WHERE station_id = %s AND owner_id = %s",
        (station_id, owner_id),
    )
    return cursor.fetchone()


def _request_counts(cursor: Any, station_id: int, start: datetime, end: datetime) -> dict[str, int]:
    cursor.execute(
        "SELECT status, COUNT(*) AS n FROM charging_request "
        "WHERE station_id = %s AND arrival_time >= %s AND arrival_time < %s GROUP BY status",
        (station_id, start, end),
    )
    by_status = {row["status"]: int(row["n"]) for row in cursor.fetchall()}
    return {
        "total": sum(by_status.values()),
        "done": by_status.get("DONE", 0),
        "no_show": by_status.get("NO_SHOW", 0),
        "cancelled": by_status.get("CANCELLED", 0),
        "failed": by_status.get("FAILED", 0),
        "open": sum(by_status.get(status, 0) for status in OPEN_STATUSES),
    }


def _done_requests(cursor: Any, station_id: int, start: datetime, end: datetime) -> list[dict[str, Any]]:
    cursor.execute(
        """
        SELECT cr.request_id, cr.arrival_time, cr.departure_time, cr.max_kw_snapshot,
               cr.shortfall_kwh,
               ses.sessions, ses.energy_kwh, ses.simulated_sessions, ses.simulated_kwh,
               ses.cost_vnd, ses.last_end,
               first_slot.port_max_kw
        FROM charging_request cr
        LEFT JOIN LATERAL (
            SELECT COUNT(*) AS sessions,
                   COALESCE(SUM(energy_kwh), 0) AS energy_kwh,
                   COUNT(*) FILTER (WHERE is_simulated) AS simulated_sessions,
                   COALESCE(SUM(energy_kwh) FILTER (WHERE is_simulated), 0) AS simulated_kwh,
                   COALESCE(SUM(cost_energy_vnd), 0) AS cost_vnd,
                   MAX(end_time) AS last_end
            FROM charging_session WHERE request_id = cr.request_id
        ) ses ON TRUE
        LEFT JOIN LATERAL (
            SELECT p.max_power_kw AS port_max_kw
            FROM schedule sc JOIN port p ON p.port_id = sc.port_id
            WHERE sc.request_id = cr.request_id AND sc.is_active
            ORDER BY sc.slot_start, sc.schedule_id
            LIMIT 1
        ) first_slot ON TRUE
        WHERE cr.station_id = %s AND cr.status = 'DONE'
          AND cr.arrival_time >= %s AND cr.arrival_time < %s
        ORDER BY cr.request_id
        """,
        (station_id, start, end),
    )
    return cursor.fetchall()


def _costs(cursor: Any, cluster_id: int, done: list[dict[str, Any]]) -> dict[str, Any]:
    """Tiền theo lịch (phiên) và mốc "Sạc ngay" cho cùng lượng điện đã nạp."""
    scheduled = charge_now = savings = Decimal(0)
    without_reference = 0
    plans = []
    for row in done:
        # Mốc "Sạc ngay" như lịch request: công suất min(cổng đầu tiên của lịch, xe); không có lịch → không có mốc.
        power = tariff_book.charge_now_power(row["port_max_kw"], row["max_kw_snapshot"])
        energy = float(row["energy_kwh"])
        scheduled += dec(row["cost_vnd"])
        plans.append((row, power, energy))
    priced = [plan for plan in plans if plan[1] > 0]
    intervals: list[tariff_book.TariffInterval] = []
    if priced:
        first = min(row["arrival_time"] for row, _, _ in priced)
        last = max(
            max(tariff_book.charge_now_end(row["arrival_time"], power, energy), row["arrival_time"] + SLOT)
            for row, power, energy in priced
        )
        intervals = tariff_book.timeline(cursor, cluster_id, first, last)
    for row, power, energy in plans:
        reference = tariff_book.charge_now_cost(intervals, row["arrival_time"], power, energy) if power > 0 else None
        if reference is None:
            without_reference += 1
            continue
        charge_now += reference
        savings += reference - dec(row["cost_vnd"])
    return {
        "scheduled_cost_vnd": float(money(scheduled)),
        "charge_now_cost_vnd": float(money(charge_now)),
        "savings_vnd": float(money(savings)),
        "requests_without_reference": without_reference,
        "method": (
            "Tiền theo lịch là tổng tiền điện các phiên đã hoàn thành. Sạc ngay là mốc tham chiếu: "
            "sạc liên tục từ giờ đến với công suất nhỏ hơn giữa cổng và xe tới khi đủ lượng điện "
            "đã nạp, giống mốc trên màn Kết quả lịch sạc. Tiết kiệm chỉ tính trên yêu cầu có mốc "
            "so sánh."
        ),
    }


def _peak(cursor: Any, station: dict[str, Any], start: datetime, end: datetime) -> dict[str, Any]:
    cursor.execute(
        f"""
        SELECT sc.slot_start, SUM(sc.power_kw) AS kw
        FROM schedule sc JOIN port p ON p.port_id = sc.port_id
        JOIN charging_request cr ON cr.request_id = sc.request_id
        WHERE p.station_id = %s AND sc.is_active AND sc.slot_start >= %s AND sc.slot_start < %s
          AND {schedule_scope.effective_slot("sc", "cr")}
        GROUP BY sc.slot_start
        ORDER BY sc.slot_start
        """,
        (station["station_id"], start, end),
    )
    slots = [(row["slot_start"], float(row["kw"])) for row in cursor.fetchall()]
    cap = float(station["station_power_kw"] or 0.0)
    peak_start, peak_kw = None, 0.0
    for slot_start, kw in slots:
        if kw > peak_kw:
            peak_start, peak_kw = slot_start, kw
    return {
        "peak_kw": round(peak_kw, 3),
        "peak_slot_start": vn_iso(peak_start),
        "station_power_kw": cap,
        "peak_pct_of_cap": round(peak_kw / cap * 100, 1) if cap > 0 else None,
        "slots_over_cap": sum(1 for _, kw in slots if kw > cap + 1e-9),
        "source": "SCHEDULE",
    }


def monthly(cursor: Any, station_id: int, owner_id: int, month: str) -> dict[str, Any] | None:
    """Báo cáo tháng ``month`` (YYYY-MM) của trạm; ``None`` nếu trạm không thuộc ``owner_id``."""
    station = _station(cursor, station_id, owner_id)
    if station is None:
        return None
    start, end = month_bounds(month)
    counts = _request_counts(cursor, station_id, start, end)
    done = _done_requests(cursor, station_id, start, end)

    sessions = sum(int(row["sessions"]) for row in done)
    simulated_sessions = sum(int(row["simulated_sessions"]) for row in done)
    is_simulated = simulated_sessions > 0
    on_time = sum(
        1 for row in done
        if float(row["shortfall_kwh"] or 0) <= SHORTFALL_TOLERANCE_KWH
        and (row["last_end"] is None or row["last_end"] <= row["departure_time"])
    )
    return {
        "station_id": int(station["station_id"]),
        "station_name": station["name"],
        "cluster_id": int(station["cluster_id"]),
        "month": month,
        "period_start": vn_iso(start),
        "period_end": vn_iso(end),
        "is_simulated": is_simulated,
        "simulated_note": SIMULATED_NOTE if is_simulated else None,
        "requests": counts,
        "energy": {
            "total_kwh": round(sum(float(row["energy_kwh"]) for row in done), 3),
            "simulated_kwh": round(sum(float(row["simulated_kwh"]) for row in done), 3),
            "sessions": sessions,
            "is_simulated": is_simulated,
        },
        "cost": _costs(cursor, int(station["cluster_id"]), done),
        "peak": _peak(cursor, station, start, end),
        "on_time": {"on_time": on_time, "done": len(done), "rate": _rate(on_time, len(done))},
        "no_show": {"count": counts["no_show"], "rate": _rate(counts["no_show"], counts["total"])},
        "service_fee": {"service_fee_vnd": None, "note": SERVICE_FEE_NOTE},
        "generated_at": datetime.now(VN_TZ).isoformat(),
    }


CSV_HEADER = ("Chỉ số", "Giá trị", "Đơn vị", "Ghi chú")


def _cell(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    if not isinstance(value, (int, float, Decimal)) and text.startswith(FORMULA_PREFIXES):
        return "'" + text
    return text


def _pct(rate: float | None) -> float | None:
    return None if rate is None else round(rate * 100, 1)


def to_csv(report: dict[str, Any]) -> str:
    """CSV một chỉ số mỗi dòng, header tiếng Việt; số liệu từ simulator ghi "Mô phỏng"."""
    simulated = "Mô phỏng" if report["is_simulated"] else ""
    requests, energy, cost, peak = report["requests"], report["energy"], report["cost"], report["peak"]
    on_time, no_show = report["on_time"], report["no_show"]
    rows = [
        ("Trạm", report["station_name"], "", f"Mã trạm #{report['station_id']}"),
        ("Tháng", report["month"], "", f"{report['period_start']} → {report['period_end']}"),
        ("Số yêu cầu (theo giờ đến)", requests["total"], "yêu cầu", ""),
        ("Hoàn thành", requests["done"], "yêu cầu", ""),
        ("Không đến", requests["no_show"], "yêu cầu", ""),
        ("Đã hủy", requests["cancelled"], "yêu cầu", ""),
        ("Thất bại", requests["failed"], "yêu cầu", ""),
        ("Đang mở", requests["open"], "yêu cầu", ""),
        ("Số phiên sạc", energy["sessions"], "phiên", simulated),
        ("Tổng điện năng đã nạp", energy["total_kwh"], "kWh", simulated),
        ("Trong đó mô phỏng", energy["simulated_kwh"], "kWh", "Mô phỏng"),
        ("Tiền điện theo lịch", cost["scheduled_cost_vnd"], "VND", simulated),
        ("Tiền điện nếu Sạc ngay", cost["charge_now_cost_vnd"], "VND",
         "Mốc tham chiếu" + (" · Mô phỏng" if simulated else "")),
        ("Tiết kiệm so với Sạc ngay", cost["savings_vnd"], "VND", simulated),
        ("Yêu cầu không có mốc Sạc ngay", cost["requests_without_reference"], "yêu cầu", ""),
        ("Đỉnh công suất theo lịch", peak["peak_kw"], "kW", f"slot {_cell(peak['peak_slot_start'])}"),
        ("Trần công suất trạm", peak["station_power_kw"], "kW", "Cấu hình"),
        ("Đỉnh so với trần", peak["peak_pct_of_cap"], "%", ""),
        ("Số slot vượt trần", peak["slots_over_cap"], "slot", ""),
        ("Tỷ lệ đúng hạn", _pct(on_time["rate"]), "%", f"{on_time['on_time']}/{on_time['done']} yêu cầu hoàn thành"),
        ("Tỷ lệ không đến", _pct(no_show["rate"]), "%", f"{no_show['count']}/{requests['total']} yêu cầu"),
        ("Phí dịch vụ", report["service_fee"]["service_fee_vnd"], "VND", report["service_fee"]["note"]),
    ]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(CSV_HEADER)
    writer.writerows([tuple(_cell(value) for value in row) for row in rows])
    return buffer.getvalue()
