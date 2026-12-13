from __future__ import annotations

import csv
import math
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any


LOCAL_TZ = timezone(timedelta(hours=7))
SLOT = timedelta(minutes=15)
CATALOG_FILES = ("grid_cluster.csv", "charging_station_cleaned.csv", "port_cleaned.csv", "tariff_window_cleaned.csv")


def parse_date_time(day: date, value: str) -> datetime:
    """Turn a CSV daily clock into an aware local datetime."""
    hours, minutes = map(int, value.split(":"))
    if hours == 24 and minutes == 0:
        return datetime.combine(day + timedelta(days=1), time(), LOCAL_TZ)
    return datetime.combine(day, time(hours, minutes), LOCAL_TZ)


def iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _clock_minutes(value: str) -> int:
    hours, minutes = map(int, value.split(":")[:2])
    return 1440 if (hours, minutes) == (23, 59) else hours * 60 + minutes


def station_hours(station: dict[str, str], start: datetime, end: datetime) -> dict[str, Any]:
    """Giờ mở cửa trong horizon: 24h gửi open_time/close_time, còn lại open_intervals hằng ngày.

    Hỗ trợ trạm mở qua đêm (đóng < mở) và "23:59" nghĩa là hết ngày; danh sách rỗng là
    trạm đóng suốt horizon (schema Station của EV-N01).
    """
    if station["is_24h"].strip().lower() == "true":
        return {"open_time": iso(start), "close_time": iso(end)}
    opening = _clock_minutes(station["open_time"])
    closing = _clock_minutes(station["close_time"])
    spans: list[list[datetime]] = []
    day = start.date() - timedelta(days=1)
    while datetime.combine(day, time(), LOCAL_TZ) < end:
        base = datetime.combine(day, time(), LOCAL_TZ)
        span_start = max(base + timedelta(minutes=opening), start)
        span_end = min(base + timedelta(minutes=closing if closing > opening else closing + 1440), end)
        if span_start < span_end:
            if spans and spans[-1][1] >= span_start:
                spans[-1][1] = max(spans[-1][1], span_end)
            else:
                spans.append([span_start, span_end])
        day += timedelta(days=1)
    return {"open_intervals": [{"start_time": iso(a), "end_time": iso(b)} for a, b in spans]}


def station_payload(station: dict[str, str], ports: list[dict[str, str]], start: datetime,
                    end: datetime) -> dict[str, Any]:
    return {
        "station_id": int(station["station_id"]),
        "station_power_kw": float(station["station_power_kw"]),
        **station_hours(station, start, end),
        "ports": [
            {
                "port_id": int(port["port_id"]),
                "connector_type": port["connector_type"],
                "control_type": port["control_type"],
                "min_power_kw": float(port["min_power_kw"]),
                "max_power_kw": float(port["max_power_kw"]),
                "status": port["status"],
            }
            for port in ports
        ],
    }


def tariffs_for(
    cluster_id: int,
    tariff_mode: str,
    start: datetime,
    end: datetime,
    tou_rows: list[dict[str, str]],
) -> list[dict[str, Any]]:
    """Build full-horizon fixed or source-CSV tariff intervals."""
    if tariff_mode == "fixed_2000_vnd_kwh":
        return [{"start_time": iso(start), "end_time": iso(end), "price_vnd_kwh": 2000.0}]

    result: list[dict[str, Any]] = []
    day = start.date()
    while datetime.combine(day, time(), LOCAL_TZ) < end:
        evn_day = "MON_SAT" if day.weekday() < 6 else "SUNDAY"
        legacy_day = "WEEKDAY" if day.weekday() < 5 else "WEEKEND"
        day_iso = day.isoformat()
        active = [
            row for row in tou_rows
            if int(row["cluster_id"]) == cluster_id
            and (row.get("valid_from") or day_iso) <= day_iso <= (row.get("valid_to") or day_iso)
        ]
        rows = [row for row in active if row["day_type"] == evn_day]
        if not rows:
            rows = [row for row in active if row["day_type"] == legacy_day]
        if not rows:
            raise ValueError(f"Thiếu biểu giá cho cụm {cluster_id} ngày {day_iso} trong CSV nguồn")
        for row in sorted(rows, key=lambda item: item["start_time"]):
            interval_start = parse_date_time(day, row["start_time"])
            interval_end = parse_date_time(day, row["end_time"])
            clipped_start = max(interval_start, start)
            clipped_end = min(interval_end, end)
            if clipped_start < clipped_end:
                result.append({
                    "start_time": iso(clipped_start),
                    "end_time": iso(clipped_end),
                    "price_vnd_kwh": float(row["price_vnd_kwh"]),
                })
        day += timedelta(days=1)

    result.sort(key=lambda item: item["start_time"])
    cursor = start
    for item in result:
        interval_start = datetime.fromisoformat(item["start_time"])
        interval_end = datetime.fromisoformat(item["end_time"])
        if interval_start != cursor:
            raise ValueError(f"Biểu giá bị hở hoặc chồng tại {cursor.isoformat()}")
        cursor = interval_end
    if cursor != end:
        raise ValueError(f"Biểu giá không phủ hết horizon đến {end.isoformat()}")
    return result


def aggregate_algorithm(
    cluster_responses: dict[str, dict[str, Any]],
    request_counts: dict[str, int],
    algorithm: str,
) -> dict[str, Any]:
    cluster_runs: dict[str, dict[str, Any]] = {}
    all_statuses: list[str] = []
    actual_algorithms: set[str] = set()
    total_shortfall = 0.0
    total_cost = 0.0
    total_solve_ms = 0.0
    total_cap_violations = 0
    weighted_on_time = 0.0
    total_requests = 0
    load_by_slot: Counter[str] = Counter()
    max_cluster_ms = 0.0

    for cluster_id, response in cluster_responses.items():
        result = next(
            run["result"] for run in response["results"]
            if run["algorithm"] == algorithm
        )
        kpi = result["kpi"]
        count = request_counts[cluster_id]
        status = result["status"]
        all_statuses.append(status)
        if result["algorithm"]:
            actual_algorithms.add(result["algorithm"])
        total_shortfall += kpi["total_shortfall_kwh"]
        total_cost += kpi["total_cost_vnd"]
        total_solve_ms += result["solve_ms"]
        total_cap_violations += kpi["cap_violations"]
        weighted_on_time += kpi["on_time_rate"] * count
        total_requests += count
        for item in result["schedules"]:
            load_by_slot[item["slot_start"]] += item["power_kw"]
        max_cluster_ms = max(max_cluster_ms, result["solve_ms"])
        cluster_runs[cluster_id] = {
            "status": status,
            "actual_algorithm": result["algorithm"],
            "fallback_reason": result["fallback_reason"],
            "solve_ms": result["solve_ms"],
            "request_count": count,
            "kpi": kpi if status != "ERROR" else None,
        }

    statuses = sorted(set(all_statuses))
    reasons = {row["fallback_reason"] for row in cluster_runs.values()}
    interruptions = [(row["kpi"] or {}).get("interruptions") for row in cluster_runs.values()]
    return {
        "requested_algorithm": algorithm,
        "actual_algorithms": sorted(actual_algorithms),
        "status": statuses[0] if len(statuses) == 1 else "MIXED",
        "status_by_cluster": {cluster: row["status"] for cluster, row in cluster_runs.items()},
        "fallback_reason": next(iter(reasons)) if len(reasons) == 1 else "MIXED",
        "fallback_reason_by_cluster": {
            cluster: row["fallback_reason"] for cluster, row in cluster_runs.items()
        },
        "solve_ms": total_solve_ms,
        "solve_ms_max_cluster": max_cluster_ms,
        "kpi": None if "ERROR" in statuses else {
            "on_time_rate": weighted_on_time / total_requests if total_requests else 1.0,
            "total_shortfall_kwh": total_shortfall,
            "total_cost_vnd": total_cost,
            "peak_power_kw": max(load_by_slot.values(), default=0.0),
            "cap_violations": total_cap_violations,
            "interruptions": sum(interruptions) if None not in interruptions else None,
        },
        "cluster_results": cluster_runs,
    }


def read_table(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def load_catalog(data_dir: Path) -> dict[str, list[dict[str, str]]]:
    return {name: read_table(data_dir / name) for name in CATALOG_FILES}


def scenario_snapshots(
    rows: list[dict[str, str]],
    catalog: dict[str, list[dict[str, str]]],
    label: str,
) -> dict[str, dict[str, Any]]:
    clusters = {
        int(row["cluster_id"]): float(row["grid_limit_kw"])
        for row in catalog["grid_cluster.csv"]
        if row["grid_limit_kw"]
    }
    stations = {
        int(row["station_id"]): row
        for row in catalog["charging_station_cleaned.csv"]
        if row["status"] == "ACTIVE"
    }
    ports_by_station: dict[int, list[dict[str, str]]] = defaultdict(list)
    for port in catalog["port_cleaned.csv"]:
        ports_by_station[int(port["station_id"])].append(port)
    requests_by_cluster: dict[int, list[dict[str, Any]]] = defaultdict(list)
    first_arrival: datetime | None = None
    last_departure: datetime | None = None
    for row in rows:
        cluster_id = int(row["cluster_id"])
        station_id = int(row["station_id"])
        station = stations.get(station_id)
        if station is None or int(station["cluster_id"]) != cluster_id:
            raise ValueError(f"Request {row['request_id']} references a non-active/wrong-cluster station")
        arrival = datetime.fromisoformat(row["arrival_time"])
        departure = datetime.fromisoformat(row["departure_time"])
        first_arrival = arrival if first_arrival is None else min(first_arrival, arrival)
        last_departure = departure if last_departure is None else max(last_departure, departure)
        requests_by_cluster[cluster_id].append({
            "request_id": int(row["request_id"]),
            "station_id": station_id,
            "connector_type": row["connector_type"],
            "battery_capacity_kwh": float(row["battery_kwh_snapshot"]),
            "current_soc_pct": float(row["soc_now"]),
            "vehicle_max_kw": float(row["max_kw_snapshot"]),
            "arrival_time": row["arrival_time"],
            "departure_time": row["departure_time"],
            "energy_needed_kwh": float(row["energy_needed_kwh"]),
            "energy_delivered_kwh": 0.0,
            "priority_weight": 1.0,
            "status": row["status"],
            "locked_port_id": None,
        })
    if first_arrival is None or last_departure is None:
        raise ValueError("Scenario has no requests")
    snapshot_time = datetime.combine(first_arrival.astimezone(LOCAL_TZ).date(), time(), LOCAL_TZ)
    horizon_slots = math.ceil((last_departure - snapshot_time).total_seconds() / SLOT.total_seconds())
    horizon_end = snapshot_time + horizon_slots * SLOT
    snapshots: dict[str, dict[str, Any]] = {}
    for cluster_id in sorted(requests_by_cluster):
        snapshots[str(cluster_id)] = {
            "cluster_id": cluster_id,
            "input_version": f"{label}-cluster-{cluster_id}",
            "snapshot_time": iso(snapshot_time),
            "slot_minutes": 15,
            "horizon_slots": horizon_slots,
            "grid_limit_kw": clusters[cluster_id],
            "stations": [
                station_payload(station, ports_by_station[station_id], snapshot_time, horizon_end)
                for station_id, station in sorted(stations.items())
                if int(station["cluster_id"]) == cluster_id
            ],
            "tariffs": tariffs_for(cluster_id, "TOU", snapshot_time, horizon_end, catalog["tariff_window_cleaned.csv"]),
            "requests": requests_by_cluster[cluster_id],
        }
    return snapshots
