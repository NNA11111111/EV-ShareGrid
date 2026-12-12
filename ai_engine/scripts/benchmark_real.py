"""Benchmark EV-N07: đo các thuật toán qua POST /ai/benchmark trên kịch bản có SHA-256.

Đường chính đọc data/benchmark/manifest.json (kịch bản tỷ lệ cầu/cung R, dữ liệu MÔ PHỎNG),
kiểm SHA-256 từng file, dựng snapshot từng cụm (trạm không 24h gửi open_intervals hằng ngày),
chạy mỗi biểu giá TOU/FLAT và tùy chọn LLF của mã cũ (git ref trước EV-N04) trong tiến trình
riêng. Các hàm build_scenario/read_inputs giữ cho scripts/measure_llf_throughput.py (10.000
request, LLF_THROUGHPUT_ONLY).

    git archive 0a8d419 ai_engine | tar -x -C /tmp/legacy
    python ai_engine/scripts/benchmark_real.py --legacy-dir /tmp/legacy \
        --code-version <git SHA> --machine "<CPU, RAM, Docker>"
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import subprocess
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from ai_engine.main import app


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "ai_engine" / "benchmark_real.json"
SEED = 42
SCENARIOS = (100, 500, 1000, 10000)
ALL_ALGORITHMS = ("MILP_MPC", "LP_MPC", "LLF", "EDF", "FCFS", "EQUAL_SHARE", "ASAP")
FAST_ALGORITHMS = ("LLF", "EDF", "FCFS", "EQUAL_SHARE", "ASAP")
THROUGHPUT_COUNTS = (1000, 10000)
LOCAL_TZ = timezone(timedelta(hours=7))
SLOT = timedelta(minutes=15)


def read_csv_at(ref: str, path: str) -> tuple[list[dict[str, str]], bytes]:
    """Read one tracked CSV from a Git ref and keep its exact bytes for hashing."""
    completed = subprocess.run(
        ["git", "-C", str(ROOT), "show", f"{ref}:{path}"],
        check=True,
        capture_output=True,
    )
    raw = completed.stdout
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    return rows, raw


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


def read_inputs(ref: str) -> tuple[dict[str, list[dict[str, str]]], dict[str, str]]:
    files = (
        "grid_cluster.csv",
        "charging_station_cleaned.csv",
        "port_cleaned.csv",
        "tariff_window_cleaned.csv",
        "vehicle_100k.csv",
        "vehicle_model_cleaned.csv",
    )
    tables: dict[str, list[dict[str, str]]] = {}
    hashes: dict[str, str] = {}
    for filename in files:
        path = f"data/{filename}"
        rows, raw = read_csv_at(ref, path)
        tables[filename] = rows
        hashes[path] = hashlib.sha256(raw).hexdigest()
    return tables, hashes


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


def build_scenario(
    count: int,
    tables: dict[str, list[dict[str, str]]],
    hashes: dict[str, str],
    dataset_ref: str,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    scenario_path = f"data/scenario_{count}_requests.csv"
    scenario_rows, scenario_bytes = read_csv_at(dataset_ref, scenario_path)
    if len(scenario_rows) != count:
        raise ValueError(f"{scenario_path}: expected {count} rows, found {len(scenario_rows)}")
    hashes[scenario_path] = hashlib.sha256(scenario_bytes).hexdigest()

    clusters = {
        int(row["cluster_id"]): float(row["grid_limit_kw"])
        for row in tables["grid_cluster.csv"]
        if row["grid_limit_kw"]
    }
    stations = {
        int(row["station_id"]): row
        for row in tables["charging_station_cleaned.csv"]
        if row["status"] == "ACTIVE"
    }
    ports_by_station: dict[int, list[dict[str, str]]] = defaultdict(list)
    active_connectors_by_station: dict[int, set[str]] = defaultdict(set)
    active_port_count = 0
    for port in tables["port_cleaned.csv"]:
        station_id = int(port["station_id"])
        ports_by_station[station_id].append(port)
        if port["status"] == "ACTIVE":
            active_connectors_by_station[station_id].add(port["connector_type"])
            active_port_count += 1
    vehicles = {
        int(row["vehicle_id"]): int(row["model_id"])
        for row in tables["vehicle_100k.csv"]
    }
    models = {
        int(row["model_id"]): row
        for row in tables["vehicle_model_cleaned.csv"]
    }
    requests_by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
    demand_by_cluster: Counter[int] = Counter()
    connector_mismatches = 0
    long_stay_requests = 0
    active_station_ids: set[int] = set()
    first_arrival: datetime | None = None
    last_departure: datetime | None = None

    for row in scenario_rows:
        cluster_id = int(row["cluster_id"])
        station_id = int(row["station_id"])
        station = stations.get(station_id)
        if station is None or int(station["cluster_id"]) != cluster_id:
            raise ValueError(f"Request {row['request_id']} references a non-active/wrong-cluster station")
        vehicle_model = models[vehicles[int(row["vehicle_id"])]]
        connector = vehicle_model["connector_type"]
        arrival = datetime.fromisoformat(row["arrival_time"])
        departure = datetime.fromisoformat(row["departure_time"])
        if first_arrival is None or arrival < first_arrival:
            first_arrival = arrival
        if last_departure is None or departure > last_departure:
            last_departure = departure
        if (departure - arrival) >= timedelta(hours=8):
            long_stay_requests += 1
        if connector not in active_connectors_by_station[station_id]:
            connector_mismatches += 1
        active_station_ids.add(station_id)
        energy = float(row["energy_needed_kwh"])
        demand_by_cluster[cluster_id] += energy
        requests_by_cluster[str(cluster_id)].append({
            "request_id": int(row["request_id"]),
            "station_id": station_id,
            "connector_type": connector,
            "battery_capacity_kwh": float(row["battery_kwh_snapshot"]),
            "current_soc_pct": float(row["soc_now"]),
            "vehicle_max_kw": float(row["max_kw_snapshot"]),
            "arrival_time": row["arrival_time"],
            "departure_time": row["departure_time"],
            "energy_needed_kwh": energy,
            "energy_delivered_kwh": 0.0,
            "priority_weight": 1.0,
            "status": row["status"],
            "locked_port_id": None,
        })

    if first_arrival is None or last_departure is None:
        raise ValueError(f"{scenario_path} is empty")
    snapshot_time = datetime.combine(first_arrival.date(), time(), LOCAL_TZ)
    horizon_slots = math.ceil((last_departure - snapshot_time).total_seconds() / SLOT.total_seconds())
    horizon_end = snapshot_time + horizon_slots * SLOT
    if horizon_slots <= 0:
        raise ValueError("Scenario horizon must contain at least one slot")

    snapshots: dict[str, dict[str, Any]] = {}
    for cluster_text, requests in requests_by_cluster.items():
        cluster_id = int(cluster_text)
        stations_for_cluster = [
            station for station in stations.values()
            if int(station["cluster_id"]) == cluster_id
        ]
        station_payloads = []
        for station in stations_for_cluster:
            station_payloads.append(
                station_payload(station, ports_by_station[int(station["station_id"])], snapshot_time, horizon_end)
            )
        snapshots[cluster_text] = {
            "cluster_id": cluster_id,
            "input_version": f"scenario-{count}-cluster-{cluster_id}",
            "snapshot_time": iso(snapshot_time),
            "slot_minutes": 15,
            "horizon_slots": horizon_slots,
            "grid_limit_kw": clusters[cluster_id],
            "stations": station_payloads,
            "tariffs": [],
            "requests": requests,
        }

    active_clusters = sorted(demand_by_cluster)
    total_capacity = sum(clusters[cluster] * 24.0 for cluster in active_clusters)
    metadata = {
        "request_count": count,
        "data_scenario_type": scenario_rows[0].get("scenario_type"),
        "benchmark_purpose": "THROUGHPUT" if count in THROUGHPUT_COUNTS else "DISPATCH_COMPARISON",
        "requests_by_cluster": {str(cluster): len(requests_by_cluster[str(cluster)]) for cluster in active_clusters},
        "demand_kwh": sum(demand_by_cluster.values()),
        "capacity_kwh": total_capacity,
        "utilization_ratio": sum(demand_by_cluster.values()) / total_capacity,
        "demand_kwh_by_cluster": {str(cluster): demand_by_cluster[cluster] for cluster in active_clusters},
        "capacity_kwh_by_cluster": {
            str(cluster): clusters[cluster] * 24.0 for cluster in active_clusters
        },
        "utilization_ratio_by_cluster": {
            str(cluster): demand_by_cluster[cluster] / (clusters[cluster] * 24.0)
            for cluster in active_clusters
        },
        "long_stay_8h_or_more_count": long_stay_requests,
        "active_station_count": len(active_station_ids),
        "active_port_count_in_catalog": active_port_count,
        "vehicle_connector_without_matching_active_port_count": connector_mismatches,
        "scenario_sha256": hashes[scenario_path],
        "horizon_slots": horizon_slots,
        "horizon_end": iso(horizon_end),
    }
    return snapshots, metadata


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


MANIFEST = ROOT / "data" / "benchmark" / "manifest.json"
MANIFEST_ALGORITHMS = ("MILP_MPC", "MASTER_LP", "LP_MPC", "LLF", "ASAP", "EDF", "FCFS", "EQUAL_SHARE")
LEGACY_REF = "0a8d419"
LEGACY_VARIANT = "LLF cũ (trước EV-N04)"
TARIFF_VARIANTS = ("TOU", "FLAT")
LEGACY_RUNNER = """
import json, sys
from fastapi.testclient import TestClient
from ai_engine.main import app
jobs = json.load(open(sys.argv[1], encoding="utf-8"))
client = TestClient(app)
out = {}
for job in jobs:
    body = {"scenario_id": job["scenario_id"], "algorithms": ["LLF"], "seed": job["seed"],
            "repeats": 1, "snapshot": job["snapshot"]}
    response = client.post("/ai/benchmark", json=body)
    if response.status_code != 200:
        raise SystemExit(job["key"] + ": " + str(response.status_code) + " " + response.text[:500])
    out[job["key"]] = response.json()
json.dump(out, open(sys.argv[2], "w", encoding="utf-8"))
"""


def sha256_lf(path: Path) -> str:
    """SHA-256 trên nội dung chuẩn hóa LF, cùng quy ước với data/benchmark/manifest.json."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def read_local(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def load_manifest(path: Path = MANIFEST, root: Path = ROOT) -> dict[str, Any]:
    """Đọc manifest và dừng nếu SHA-256 của bất kỳ file kịch bản, catalog hay biểu giá lệch."""
    manifest = json.loads(path.read_text(encoding="utf-8"))
    expected = {entry["file"]: entry["sha256"] for entry in manifest["scenarios"]}
    expected.update(manifest["catalog"])
    expected.update({item["file"]: item["sha256"] for item in manifest["tariff_variants"].values()})
    mismatched = sorted(name for name, digest in expected.items() if sha256_lf(root / name) != digest)
    if mismatched:
        raise ValueError("SHA-256 lệch manifest (sinh lại bằng scripts/generate_100k_data.py --ratio): "
                         + ", ".join(mismatched))
    return manifest


def load_tables(root: Path = ROOT, manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    stations = read_local(root / "data" / "charging_station_cleaned.csv")
    ports_by_station: dict[int, list[dict[str, str]]] = defaultdict(list)
    for port in read_local(root / "data" / "port_cleaned.csv"):
        ports_by_station[int(port["station_id"])].append(port)
    variants = (manifest or {}).get("tariff_variants", {
        "TOU": {"file": "data/tariff_window_cleaned.csv"},
        "FLAT": {"file": "data/benchmark/tariff_flat_2700.csv"},
    })
    return {
        "clusters": {int(row["cluster_id"]): float(row["grid_limit_kw"])
                     for row in read_local(root / "data" / "grid_cluster.csv") if row["grid_limit_kw"]},
        "stations": {int(row["station_id"]): row for row in stations if row["status"] == "ACTIVE"},
        "ports": ports_by_station,
        "tariffs": {name: read_local(root / item["file"]) for name, item in variants.items()},
    }


def manifest_snapshots(entry: dict[str, Any], tables: dict[str, Any],
                       root: Path = ROOT) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Snapshot từng cụm của một kịch bản manifest (chưa gắn biểu giá).

    Request giữ connector_type và max_kw_snapshot của CSV (bãi Hướng B: ô tô CCS2 sạc AC qua
    Type2); kịch bản bãi chỉ gửi trạm bãi. Không gửi time_budget_ms: dùng ngân sách mặc định.
    """
    rows = read_local(root / entry["file"])
    start = datetime.fromisoformat(entry["window_start"])
    last = max([datetime.fromisoformat(entry["window_end"])]
               + [datetime.fromisoformat(row["departure_time"]) for row in rows])
    horizon_slots = math.ceil((last - start) / SLOT)
    end = start + horizon_slots * SLOT
    by_cluster: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        by_cluster[row["cluster_id"]].append(row)
    snapshots = {}
    for cluster_text, requests in sorted(by_cluster.items()):
        cluster_id = int(cluster_text)
        if entry.get("lot_station_id") is not None:
            station_ids = [int(entry["lot_station_id"])]
        else:
            station_ids = sorted(sid for sid, row in tables["stations"].items()
                                 if int(row["cluster_id"]) == cluster_id)
        snapshots[cluster_text] = {
            "cluster_id": cluster_id,
            "input_version": f"{entry['name']}-cluster-{cluster_id}",
            "snapshot_time": iso(start),
            "slot_minutes": 15,
            "horizon_slots": horizon_slots,
            "grid_limit_kw": tables["clusters"][cluster_id],
            "stations": [station_payload(tables["stations"][sid], tables["ports"][sid], start, end)
                         for sid in station_ids],
            "tariffs": [],
            "requests": [{
                "request_id": int(row["request_id"]),
                "station_id": int(row["station_id"]),
                "connector_type": row["connector_type"],
                "battery_capacity_kwh": float(row["battery_kwh_snapshot"]),
                "current_soc_pct": float(row["soc_now"]),
                "eta": float(row["eta"]),
                "vehicle_max_kw": float(row["max_kw_snapshot"]),
                "arrival_time": row["arrival_time"],
                "departure_time": row["departure_time"],
                "energy_needed_kwh": float(row["energy_needed_kwh"]),
                "energy_delivered_kwh": 0.0,
                "priority_weight": 1.0,
                "status": row["status"],
                "locked_port_id": None,
            } for row in requests],
        }
    info = {"horizon_slots": horizon_slots, "horizon_end": iso(end),
            "requests_by_cluster": {c: len(r) for c, r in sorted(by_cluster.items())}}
    return snapshots, info


def run_legacy(legacy_dir: Path, jobs: list[dict[str, Any]]) -> dict[str, Any]:
    """Chạy LLF của mã cũ (thư mục giải nén từ git ref) trong một tiến trình riêng."""
    import os
    import sys
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder) / "jobs.json", Path(folder) / "out.json"
        source.write_text(json.dumps(jobs), encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(legacy_dir)}
        subprocess.run([sys.executable, "-c", LEGACY_RUNNER, str(source), str(target)],
                       cwd=legacy_dir, env=env, check=True)
        return json.loads(target.read_text(encoding="utf-8"))


def _settings() -> dict[str, Any]:
    from ai_engine import settings

    return {name: getattr(settings, name) for name in (
        "DEFAULT_TIME_BUDGET_MS", "LARGE_SCENARIO_TIME_BUDGET_MS", "SMALL_SCENARIO_REQUEST_LIMIT",
        "DECOMPOSE_THRESHOLD", "MPC_BLOCK_MINUTES", "MPC_FINE_HOURS", "STATION_MILP_LIMIT",
        "MASTER_LP_THREADS", "SOLVER_PROCESSES")}


def _milestone(entry: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": entry["name"],
        "kind": entry["kind"],
        "scenario_type": entry["kind"],
        "data_scenario_type": entry["kind"],
        "benchmark_purpose": "DISPATCH_COMPARISON",
        "profile": entry["profile"],
        "seed": entry["seed"],
        "target_ratio": entry["target_ratio"],
        "request_count": entry["request_count"],
        "file": entry["file"],
        "sha256": entry["sha256"],
        "lot_station_id": entry.get("lot_station_id"),
        "window_start": entry["window_start"],
        "window_end": entry["window_end"],
        "clusters": {
            cluster: {key: scope[key] for key in ("requests", "demand_kwh", "capacity_kwh", "actual_ratio")}
            for cluster, scope in entry["clusters"].items()
        },
        **info,
        "tariffs": [],
    }


def run_manifest(args: argparse.Namespace) -> dict[str, Any]:
    manifest = load_manifest(Path(args.manifest))
    tables = load_tables(ROOT, manifest)
    names = set(filter(None, (args.scenarios or "").split(",")))
    algorithms = [a for a in args.algorithms.split(",") if a]
    tariffs = [t for t in args.tariffs.split(",") if t]
    client = TestClient(app)
    milestones, legacy_jobs = [], []
    for entry in manifest["scenarios"]:
        if names and entry["name"] not in names:
            continue
        snapshots, info = manifest_snapshots(entry, tables)
        milestone = _milestone(entry, info)
        demand = {c: scope["demand_kwh"] for c, scope in entry["clusters"].items()}
        for tariff in tariffs:
            responses = {}
            for cluster_text, snapshot in snapshots.items():
                start = datetime.fromisoformat(snapshot["snapshot_time"])
                end = start + snapshot["horizon_slots"] * SLOT
                payload = {**snapshot, "tariffs": tariffs_for(int(cluster_text), tariff, start, end,
                                                              tables["tariffs"][tariff])}
                scenario_id = f"{entry['name']}-{tariff}-c{cluster_text}"
                response = client.post("/ai/benchmark", json={
                    "scenario_id": scenario_id, "algorithms": algorithms, "seed": SEED,
                    "repeats": 1, "snapshot": payload})
                if response.status_code != 200:
                    raise RuntimeError(f"{scenario_id}: POST /ai/benchmark {response.status_code}: {response.text}")
                responses[cluster_text] = response.json()
                if args.legacy_dir:
                    legacy_jobs.append({"key": f"{entry['name']}|{tariff}|{cluster_text}",
                                        "scenario_id": scenario_id, "seed": SEED, "snapshot": payload})
            rows = []
            for algorithm in algorithms:
                row = aggregate_algorithm(responses, info["requests_by_cluster"], algorithm)
                if row["kpi"] is not None:
                    row["kpi"]["delivered_kwh"] = sum(demand.values()) - row["kpi"]["total_shortfall_kwh"]
                row["fairness_by_cluster"] = {
                    c: (r["kpi"] or {}).get("fairness") for c, r in row["cluster_results"].items()}
                rows.append(row)
            milestone["tariffs"].append({"tariff": tariff, "algorithms": rows})
            summary = "; ".join(
                f"{r['requested_algorithm']} {r['status']} thiếu {((r['kpi'] or {}).get('total_shortfall_kwh') or 0):.1f} kWh "
                f"{r['solve_ms']:.0f} ms" for r in rows)
            print(f"{entry['name']} | {tariff} | {summary}", flush=True)
        milestones.append(milestone)

    if args.legacy_dir and legacy_jobs:
        legacy = run_legacy(Path(args.legacy_dir), legacy_jobs)
        for milestone in milestones:
            demand = {c: scope["demand_kwh"] for c, scope in milestone["clusters"].items()}
            for tariff in milestone["tariffs"]:
                responses = {key.rsplit("|", 1)[1]: value for key, value in legacy.items()
                             if key.startswith(f"{milestone['name']}|{tariff['tariff']}|")}
                row = aggregate_algorithm(responses, milestone["requests_by_cluster"], "LLF")
                if row["kpi"] is not None:
                    row["kpi"]["delivered_kwh"] = sum(demand.values()) - row["kpi"]["total_shortfall_kwh"]
                row["variant"] = f"{LEGACY_VARIANT}, {args.legacy_ref}"
                tariff["algorithms"].append(row)
        print(f"LLF cũ ({args.legacy_ref}): {len(legacy_jobs)} snapshot", flush=True)

    tou = tables["tariffs"]["TOU"]
    return {
        "title": "EV ShareGrid AI Engine – benchmark EV-N07 trên kịch bản tỷ lệ cầu/cung R (dữ liệu MÔ PHỎNG)",
        "label": args.label,
        "measured_on": datetime.now(LOCAL_TZ).date().isoformat(),
        "measured_at": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"),
        "seed": SEED,
        "code_version": args.code_version,
        "machine": args.machine,
        "data_label": "SIMULATED",
        "settings": _settings(),
        "source": {
            "manifest": str(Path(args.manifest).resolve().relative_to(ROOT)).replace("\\", "/"),
            "manifest_sha256": sha256_lf(Path(args.manifest)),
            "manifest_code_version": manifest["code_version"],
            "catalog_sha256": manifest["catalog"],
            "endpoint_client": "FastAPI TestClient POST /ai/benchmark, mỗi cụm một lượt gọi, không gửi time_budget_ms",
            "legacy_llf": {"ref": args.legacy_ref, "variant": LEGACY_VARIANT} if args.legacy_dir else None,
            "assumptions": {
                "energy_delivered_kwh": 0.0,
                "priority_weight": 1.0,
                "station_hours": "Trạm 24h gửi open_time/close_time; trạm khác gửi open_intervals hằng ngày.",
                "lot_scenarios": "Kịch bản bãi Hướng B chỉ gửi trạm bãi; ô tô CCS2 sạc AC qua Type2 (max_ac_kw).",
                "cluster_execution": "Cộng chi phí, thiếu hụt, solve_ms và vi phạm theo cụm; on-time theo số request; đỉnh từ lịch gộp theo slot; solve_ms_max_cluster là cụm chậm nhất.",
            },
        },
        "tariffs": {
            "TOU": {"source": manifest["tariff_variants"]["TOU"]["file"],
                    "rates_vnd_kwh": sorted({float(row["price_vnd_kwh"]) for row in tou}),
                    "label": manifest["tariff_variants"]["TOU"]["label"]},
            "FLAT": {"source": manifest["tariff_variants"]["FLAT"]["file"],
                     "price_vnd_kwh": manifest["tariff_variants"]["FLAT"]["price_vnd_kwh"],
                     "label": manifest["tariff_variants"]["FLAT"]["label"]},
        },
        "algorithms": algorithms + ([f"LLF ({LEGACY_VARIANT})"] if args.legacy_dir else []),
        "milestones": milestones,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default=str(MANIFEST))
    parser.add_argument("--scenarios", help="Tên kịch bản, cách nhau dấu phẩy (mặc định: tất cả)")
    parser.add_argument("--algorithms", default=",".join(MANIFEST_ALGORITHMS))
    parser.add_argument("--tariffs", default=",".join(TARIFF_VARIANTS))
    parser.add_argument("--legacy-dir", help="Thư mục chứa ai_engine giải nén từ --legacy-ref (git archive)")
    parser.add_argument("--legacy-ref", default=LEGACY_REF)
    parser.add_argument("--code-version", required=True, help="git SHA của mã đang đo")
    parser.add_argument("--machine", required=True, help="Mô tả máy đo (CPU, RAM, Docker)")
    parser.add_argument("--label", default="main")
    parser.add_argument("--output", default=str(OUTPUT))
    args = parser.parse_args()
    report = run_manifest(args)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Đã ghi {args.output}")


if __name__ == "__main__":
    main()
