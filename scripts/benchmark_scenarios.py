"""Kịch bản benchmark theo tỷ lệ cầu/cung R cho EV-N07 (dữ liệu MÔ PHỎNG).

R của một phạm vi (cụm, hoặc một bãi Hướng B) = Σ energy_needed_kwh / năng lượng cấp được
tối đa trong cửa sổ của hồ sơ, chỉ tính lúc trạm mở cửa. Mỗi slot 15 phút cấp được

    min(grid_limit_kw, Σ trạm đang mở min(station_power_kw, Σ kW cổng ACTIVE có đầu nối của nhóm xe)) × 0,25 h

Số request tăng dần tới khi R đạt mục tiêu; request cuối được cắt bớt kWh để R nằm trong ± 2 %.

Năng lượng mỗi request lấy theo SOC (đến 10–50 %, mục tiêu 70–100 %) rồi giới hạn bởi
thời gian đỗ × min(max_kw xe, kW cổng), để R không bị thổi phồng bởi yêu cầu bất khả thi.
Xe máy (pin 3,5 kWh) vì vậy chỉ xin khoảng 0,5–3 kWh.

Chỉ dùng thư viện chuẩn (random, csv): cùng seed cho cùng byte trên mọi máy và mọi phiên bản
numpy/pandas. Test sinh lại kịch bản và so SHA-256 với data/benchmark/manifest.json.

Chạy: python scripts/generate_100k_data.py --ratio
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import random
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
BENCHMARK_DIR = DATA_DIR / "benchmark"
LOCAL_TZ = timezone(timedelta(hours=7))
SIM_DAY = date(2026, 11, 18)  # thứ Tư: biểu giá MON_SAT
SLOT = timedelta(minutes=15)
SLOT_HOURS = 0.25
ETA = 0.90
RATIO_TOLERANCE = 0.02
MATRIX_RATIOS = (0.5, 0.8, 1.0, 1.2)
MATRIX_PROFILES = ("OVERNIGHT", "WORKPLACE", "HOTSPOT")
BASE_SEED = 42
REPEAT_SEEDS = (43, 44)
REPEAT_RATIO = 1.0
LOT_SCENARIOS = ((901, "WORKPLACE"), (904, "OVERNIGHT"))
LOT_RATIOS = (0.8, 1.0)
HOTSPOT_CLUSTER = 1
FLAT_PRICE_VND_KWH = 2700
SOC_NOW_RANGE = (10.0, 50.0)
SOC_TARGET_MIN = 70.0
MIN_TRIM_KWH = 0.2
DATA_LABEL = "SIMULATED"
CATALOG_FILES = (
    "port_cleaned.csv",
    "charging_station_cleaned.csv",
    "tariff_window_cleaned.csv",
    "grid_cluster.csv",
    "vehicle_model_cleaned.csv",
    "vehicle_100k.csv",
)
GENERATOR_FILE = "scripts/benchmark_scenarios.py"
FLAT_TARIFF_FILE = "tariff_flat_2700.csv"
CSV_COLUMNS = (
    "request_id", "scenario_name", "scenario_type", "behavior_profile", "data_label",
    "user_id", "vehicle_id", "model_id", "vehicle_type", "cluster_id", "station_id",
    "connector_type", "arrival_time", "departure_time", "soc_now", "soc_target",
    "battery_kwh_snapshot", "max_kw_snapshot", "eta", "energy_needed_kwh", "status",
)


@dataclass(frozen=True)
class Profile:
    """Cửa sổ và phân bố giờ của một hồ sơ; mốc giờ tính từ 00:00 ngày mô phỏng."""

    name: str
    window: tuple[timedelta, timedelta]
    arrival: tuple[timedelta, timedelta]  # [đầu, cuối) theo slot 15 phút
    departure: tuple[timedelta, timedelta] | None  # [đầu, cuối] theo slot 15 phút
    dwell_minutes: tuple[int, int] | None = None  # [ít nhất, nhiều nhất], bước 15 phút


def _hours(value: float) -> timedelta:
    return timedelta(hours=value)


PROFILES = {
    # Đến 18–23 h, rời 6–8 h hôm sau.
    "OVERNIGHT": Profile("OVERNIGHT", (_hours(18), _hours(32)), (_hours(18), _hours(23)),
                         (_hours(30), _hours(32))),
    # Đến 7–9 h, rời 16–18 h.
    "WORKPLACE": Profile("WORKPLACE", (_hours(7), _hours(18)), (_hours(7), _hours(9)),
                         (_hours(16), _hours(18))),
    # Dồn cụm 1, đến 17:00–20:00, ở 1–3 h.
    "HOTSPOT": Profile("HOTSPOT", (_hours(17), _hours(23)), (_hours(17), _hours(20)),
                       None, (60, 180)),
}


@dataclass
class Station:
    station_id: int
    cluster_id: int
    power_kw: float
    is_24h: bool
    open_minute: int
    close_minute: int
    port_kw: dict[str, float]  # Σ kW cổng ACTIVE theo đầu nối
    port_count: dict[str, int]
    port_rate_kw: dict[str, float]  # kW cổng lớn nhất theo đầu nối (ON_OFF: P_on)

    def open_slot(self, start: datetime) -> bool:
        """Trạm mở suốt slot 15 phút bắt đầu tại ``start``."""
        if self.is_24h:
            return True
        minute = start.hour * 60 + start.minute
        end = minute + 15
        if self.open_minute < self.close_minute:
            return self.open_minute <= minute and end <= self.close_minute
        return minute >= self.open_minute or end <= self.close_minute

    def open_during(self, start: datetime, end: datetime) -> bool:
        return all(self.open_slot(slot) for slot in _slots(start, end))

    def supply_kw(self, connectors: set[str]) -> float:
        ports = sum(kw for connector, kw in self.port_kw.items() if connector in connectors)
        return min(self.power_kw, ports)


@dataclass(frozen=True)
class VehicleSpec:
    vehicle_id: int
    user_id: int
    model_id: int
    vehicle_type: str
    connector: str
    max_kw: float
    battery_kwh: float


@dataclass
class Catalog:
    grid_limit_kw: dict[int, float]
    stations: dict[int, Station]
    models: dict[int, dict[str, str]]
    vehicles: list[tuple[int, int, int]]  # (vehicle_id, user_id, model_id)


def _slots(start: datetime, end: datetime) -> Iterable[datetime]:
    cursor = start
    while cursor < end:
        yield cursor
        cursor += SLOT


def _clock_minutes(value: str) -> int:
    hours, minutes = map(int, value.split(":")[:2])
    total = hours * 60 + minutes
    return 1440 if total == 23 * 60 + 59 else total


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def file_sha256(path: Path) -> str:
    """SHA-256 trên nội dung chuẩn hóa LF (bằng blob git, không phụ thuộc core.autocrlf)."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load_catalog(data_dir: Path = DATA_DIR) -> Catalog:
    clusters = {
        int(row["cluster_id"]): float(row["grid_limit_kw"])
        for row in _read_csv(data_dir / "grid_cluster.csv")
        if row.get("grid_limit_kw")
    }
    ports_by_station: dict[int, list[dict[str, str]]] = {}
    for port in _read_csv(data_dir / "port_cleaned.csv"):
        if port["status"] == "ACTIVE":
            ports_by_station.setdefault(int(port["station_id"]), []).append(port)
    stations: dict[int, Station] = {}
    for row in _read_csv(data_dir / "charging_station_cleaned.csv"):
        if row["status"] != "ACTIVE":
            continue
        station_id = int(row["station_id"])
        port_kw: dict[str, float] = {}
        port_count: dict[str, int] = {}
        port_rate: dict[str, float] = {}
        for port in ports_by_station.get(station_id, []):
            connector = port["connector_type"]
            kw = float(port["max_power_kw"])
            port_kw[connector] = port_kw.get(connector, 0.0) + kw
            port_count[connector] = port_count.get(connector, 0) + 1
            port_rate[connector] = max(port_rate.get(connector, 0.0), kw)
        stations[station_id] = Station(
            station_id=station_id,
            cluster_id=int(row["cluster_id"]),
            power_kw=float(row["station_power_kw"]),
            is_24h=row["is_24h"].strip().lower() == "true",
            open_minute=_clock_minutes(row["open_time"]),
            close_minute=_clock_minutes(row["close_time"]),
            port_kw=port_kw,
            port_count=port_count,
            port_rate_kw=port_rate,
        )
    models = {int(row["model_id"]): row for row in _read_csv(data_dir / "vehicle_model_cleaned.csv")}
    vehicles = [
        (int(row["vehicle_id"]), int(row["user_id"]), int(row["model_id"]))
        for row in _read_csv(data_dir / "vehicle_100k.csv")
    ]
    return Catalog(clusters, stations, models, vehicles)


def vehicle_spec(catalog: Catalog, vehicle: tuple[int, int, int], ac_via_type2: bool) -> VehicleSpec | None:
    """Thông số xe cho kịch bản; ``ac_via_type2`` cho xe CCS2 sạc AC qua cổng Type2 ở bãi.

    Đầu CCS2 (Combo 2) gồm phần Type2 AC, nên ở bãi chỉ có cổng Type2 xe CCS2 sạc AC với
    công suất max_ac_kw của hãng; mẫu không công bố max_ac_kw thì bị loại.
    """
    vehicle_id, user_id, model_id = vehicle
    model = catalog.models[model_id]
    connector = model["connector_type"]
    max_kw = float(model["max_kw"])
    if ac_via_type2:
        if connector == "CCS2":
            if not model.get("max_ac_kw"):
                return None
            connector, max_kw = "Type2", float(model["max_ac_kw"])
        elif connector != "AC_HOME":
            return None
    return VehicleSpec(vehicle_id, user_id, model_id, model["vehicle_type"], connector, max_kw,
                       float(model["battery_kwh"]))


def capacity_kwh(stations: list[Station], grid_limit_kw: float, profile: Profile,
                 connectors: set[str]) -> float:
    """Năng lượng cấp được tối đa trong cửa sổ hồ sơ, chỉ tính slot trạm mở cửa."""
    base = datetime.combine(SIM_DAY, time(), LOCAL_TZ)
    total = 0.0
    for slot in _slots(base + profile.window[0], base + profile.window[1]):
        supply = sum(station.supply_kw(connectors) for station in stations if station.open_slot(slot))
        total += min(grid_limit_kw, supply) * SLOT_HOURS
    return total


def _slot_offset(rng: random.Random, start: timedelta, end: timedelta, inclusive: bool) -> timedelta:
    count = int((end - start) / SLOT) + (1 if inclusive else 0)
    return start + SLOT * rng.randrange(count)


def sample_times(profile: Profile, rng: random.Random) -> tuple[datetime, datetime]:
    base = datetime.combine(SIM_DAY, time(), LOCAL_TZ)
    arrival = base + _slot_offset(rng, *profile.arrival, inclusive=False)
    if profile.departure is not None:
        departure = base + _slot_offset(rng, *profile.departure, inclusive=True)
    else:
        low, high = profile.dwell_minutes
        departure = arrival + SLOT * rng.randint(low // 15, high // 15)
    return arrival, departure


def _floor(value: float, digits: int) -> float:
    scale = 10 ** digits
    return math.floor(value * scale + 1e-9) / scale


def _energy_kwh(soc_now: float, soc_target: float, battery_kwh: float) -> float:
    return _floor((soc_target - soc_now) / 100.0 * battery_kwh / ETA, 4)


def _soc_for_energy(soc_now: float, energy_kwh: float, battery_kwh: float) -> float:
    return _floor(soc_now + energy_kwh * ETA / battery_kwh * 100.0, 2)


def draw_request(rng: random.Random, spec: VehicleSpec, profile: Profile,
                 stations: list[Station]) -> dict | None:
    """Một request hợp lệ: trạm mở suốt thời gian đỗ, có cổng cùng đầu nối, kWh khả thi."""
    arrival, departure = sample_times(profile, rng)
    eligible = [
        station for station in stations
        if spec.connector in station.port_kw and station.open_during(arrival, departure)
    ]
    if not eligible:
        return None
    station = eligible[rng.randrange(len(eligible))]
    rate_kw = min(spec.max_kw, station.port_rate_kw[spec.connector])
    dwell_hours = (departure - arrival).total_seconds() / 3600.0
    soc_now = round(rng.uniform(*SOC_NOW_RANGE), 2)
    soc_target = round(rng.uniform(max(SOC_TARGET_MIN, soc_now + 10.0), 100.0), 2)
    energy_cap = dwell_hours * rate_kw
    if _energy_kwh(soc_now, soc_target, spec.battery_kwh) > energy_cap:
        soc_target = _soc_for_energy(soc_now, energy_cap, spec.battery_kwh)
    return {
        "spec": spec,
        "station": station,
        "arrival": arrival,
        "departure": departure,
        "soc_now": soc_now,
        "soc_target": soc_target,
        "energy_kwh": _energy_kwh(soc_now, soc_target, spec.battery_kwh),
    }


def _trim(draft: dict, energy_kwh: float) -> dict:
    spec = draft["spec"]
    soc_target = _soc_for_energy(draft["soc_now"], energy_kwh, spec.battery_kwh)
    return {**draft, "soc_target": soc_target,
            "energy_kwh": _energy_kwh(draft["soc_now"], soc_target, spec.battery_kwh)}


class VehiclePicker:
    """Bốc xe không lặp trong một kịch bản (một xe không có hai request chồng giờ)."""

    def __init__(self, rng: random.Random, pools: dict[str, list[VehicleSpec]]):
        self.rng = rng
        self.pools = pools
        self.used: set[int] = set()

    def pick(self, pool: str) -> VehicleSpec:
        candidates = self.pools[pool]
        for _ in range(len(candidates) * 4):
            spec = candidates[self.rng.randrange(len(candidates))]
            if spec.vehicle_id not in self.used:
                self.used.add(spec.vehicle_id)
                return spec
        raise ValueError(f"Hết xe chưa dùng trong nhóm {pool}")


def fill_scope(rng: random.Random, picker: VehiclePicker, profile: Profile, stations: list[Station],
               target_kwh: float, car_share: float | None = None) -> list[dict]:
    """Thêm request tới khi tổng kWh đạt ``target_kwh``; request cuối được cắt bớt cho khớp."""
    rows: list[dict] = []
    total = 0.0
    misses = 0
    while total < target_kwh - MIN_TRIM_KWH:
        if car_share is None:
            pool = "all"
        else:
            pool = "car" if rng.random() < car_share else "motorbike"
        draft = draw_request(rng, picker.pick(pool), profile, stations)
        if draft is None or draft["energy_kwh"] <= 0:
            misses += 1
            if misses > 10_000:
                raise ValueError(f"Không sinh được request hợp lệ cho hồ sơ {profile.name}")
            continue
        if total + draft["energy_kwh"] > target_kwh:
            draft = _trim(draft, target_kwh - total)
            if draft["energy_kwh"] <= 0:
                break
        rows.append(draft)
        total += draft["energy_kwh"]
    return rows


def _peak_concurrency(rows: list[dict]) -> dict[str, int]:
    events: dict[str, list[tuple[datetime, int]]] = {}
    for row in rows:
        connector = row["spec"].connector
        events.setdefault(connector, []).extend(((row["arrival"], 1), (row["departure"], -1)))
    peaks = {}
    for connector, items in events.items():
        current = peak = 0
        for _moment, delta in sorted(items, key=lambda item: (item[0], item[1])):
            current += delta
            peak = max(peak, current)
        peaks[connector] = peak
    return dict(sorted(peaks.items()))


def _scope_metrics(rows: list[dict], stations: list[Station], target_ratio: float,
                   capacity: float, connectors: set[str]) -> dict:
    demand = sum(row["energy_kwh"] for row in rows)
    by_type: dict[str, int] = {}
    for row in rows:
        by_type[row["spec"].vehicle_type] = by_type.get(row["spec"].vehicle_type, 0) + 1
    ports: dict[str, int] = {}
    for station in stations:
        for connector, count in station.port_count.items():
            if connector in connectors:
                ports[connector] = ports.get(connector, 0) + count
    return {
        "target_ratio": target_ratio,
        "actual_ratio": round(demand / capacity, 6) if capacity else None,
        "demand_kwh": round(demand, 4),
        "capacity_kwh": round(capacity, 4),
        "requests": len(rows),
        "requests_by_vehicle_type": dict(sorted(by_type.items())),
        "ports_by_connector": dict(sorted(ports.items())),
        "peak_concurrent_requests_by_connector": _peak_concurrency(rows),
        "stations": sorted({row["station"].station_id for row in rows}),
    }


def _pools(catalog: Catalog, ac_via_type2: bool) -> dict[str, list[VehicleSpec]]:
    pools: dict[str, list[VehicleSpec]] = {"all": [], "car": [], "motorbike": []}
    for vehicle in catalog.vehicles:
        spec = vehicle_spec(catalog, vehicle, ac_via_type2)
        if spec is None:
            continue
        pools["all"].append(spec)
        pools["car" if spec.vehicle_type == "CAR" else "motorbike"].append(spec)
    return pools


def generate_scenario(catalog: Catalog, name: str, kind: str, profile_name: str,
                      target_ratio: float, seed: int, lot_station_id: int | None = None) -> tuple[list[dict], dict]:
    """Sinh một kịch bản; trả (dòng CSV, khối manifest không gồm file/SHA)."""
    profile = PROFILES[profile_name]
    rng = random.Random(seed)
    base = datetime.combine(SIM_DAY, time(), LOCAL_TZ)
    scopes: list[tuple[str, list[Station], float, float | None]] = []
    if lot_station_id is not None:
        station = catalog.stations[lot_station_id]
        pools = _pools(catalog, ac_via_type2=True)
        car_ports = station.port_count.get("Type2", 0)
        car_share = car_ports / max(sum(station.port_count.values()), 1)
        scopes.append((str(station.cluster_id), [station], catalog.grid_limit_kw[station.cluster_id], car_share))
    else:
        pools = _pools(catalog, ac_via_type2=False)
        clusters = [HOTSPOT_CLUSTER] if profile_name == "HOTSPOT" else sorted({
            station.cluster_id for station in catalog.stations.values()
        })
        for cluster_id in clusters:
            members = [s for s in catalog.stations.values() if s.cluster_id == cluster_id]
            scopes.append((str(cluster_id), members, catalog.grid_limit_kw[cluster_id], None))

    picker = VehiclePicker(rng, pools)
    connectors = {spec.connector for spec in pools["all"]}
    rows: list[dict] = []
    scope_meta: dict[str, dict] = {}
    for cluster_key, stations, limit_kw, car_share in scopes:
        usable = {c for c in connectors if any(c in s.port_kw for s in stations)}
        capacity = capacity_kwh(stations, limit_kw, profile, usable)
        scope_rows = fill_scope(rng, picker, profile, stations, target_ratio * capacity, car_share)
        meta = _scope_metrics(scope_rows, stations, target_ratio, capacity, usable)
        if abs(meta["actual_ratio"] - target_ratio) > RATIO_TOLERANCE * target_ratio:
            raise ValueError(f"{name} cụm {cluster_key}: R={meta['actual_ratio']} lệch quá ± 2 %")
        meta["grid_limit_kw"] = limit_kw
        scope_meta[cluster_key] = meta
        rows.extend(scope_rows)

    csv_rows = []
    for request_id, row in enumerate(rows, start=1):
        spec: VehicleSpec = row["spec"]
        csv_rows.append({
            "request_id": request_id,
            "scenario_name": name,
            "scenario_type": kind,
            "behavior_profile": profile_name,
            "data_label": DATA_LABEL,
            "user_id": spec.user_id,
            "vehicle_id": spec.vehicle_id,
            "model_id": spec.model_id,
            "vehicle_type": spec.vehicle_type,
            "cluster_id": row["station"].cluster_id,
            "station_id": row["station"].station_id,
            "connector_type": spec.connector,
            "arrival_time": row["arrival"].isoformat(timespec="seconds"),
            "departure_time": row["departure"].isoformat(timespec="seconds"),
            "soc_now": f"{row['soc_now']:.2f}",
            "soc_target": f"{row['soc_target']:.2f}",
            "battery_kwh_snapshot": f"{spec.battery_kwh:g}",
            "max_kw_snapshot": f"{spec.max_kw:g}",
            "eta": f"{ETA:g}",
            "energy_needed_kwh": f"{row['energy_kwh']:.4f}",
            "status": "PENDING",
        })
    meta = {
        "name": name,
        "kind": kind,
        "profile": profile_name,
        "seed": seed,
        "target_ratio": target_ratio,
        "window_start": (base + profile.window[0]).isoformat(timespec="seconds"),
        "window_end": (base + profile.window[1]).isoformat(timespec="seconds"),
        "request_count": len(csv_rows),
        "clusters": scope_meta,
    }
    if lot_station_id is not None:
        meta["lot_station_id"] = lot_station_id
        meta["vehicle_mix"] = ("Ô tô : xe máy theo tỷ lệ số cổng Type2 : AC_HOME của bãi; ô tô CCS2 sạc AC "
                               "qua cổng Type2 với max_ac_kw của hãng (mẫu không công bố max_ac_kw bị loại).")
    return csv_rows, meta


def write_csv(path: Path, rows: list[dict], columns: Iterable[str] = CSV_COLUMNS) -> None:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(columns), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buffer.getvalue().encode("utf-8"))


def scenario_plan() -> list[tuple[str, str, str, float, int, int | None]]:
    """(tên, loại, hồ sơ, R, seed, trạm bãi) của toàn bộ bộ kịch bản."""
    plan = []
    for profile in MATRIX_PROFILES:
        for ratio in MATRIX_RATIOS:
            plan.append((_name(profile, ratio, BASE_SEED), "RATIO_MATRIX", profile, ratio, BASE_SEED, None))
    for profile in MATRIX_PROFILES:
        for seed in REPEAT_SEEDS:
            plan.append((_name(profile, REPEAT_RATIO, seed), "SEED_REPEAT", profile, REPEAT_RATIO, seed, None))
    for station_id, profile in LOT_SCENARIOS:
        for ratio in LOT_RATIOS:
            plan.append((f"lot{station_id}_" + _name(profile, ratio, BASE_SEED), "LOT_HUONG_B", profile,
                         ratio, BASE_SEED, station_id))
    return plan


def _name(profile: str, ratio: float, seed: int) -> str:
    return f"{profile.lower()}_r{round(ratio * 100):03d}_s{seed}"


def flat_tariff_rows(catalog: Catalog) -> list[dict]:
    rows = []
    for cluster_id in sorted(catalog.grid_limit_kw):
        for day_type in ("MON_SAT", "SUNDAY"):
            rows.append({
                "tariff_id": len(rows) + 1,
                "cluster_id": cluster_id,
                "day_type": day_type,
                "band": "NORMAL",
                "start_time": "00:00",
                "end_time": "24:00",
                "price_vnd_kwh": FLAT_PRICE_VND_KWH,
                "source_ref": ("GIẢ ĐỊNH: giá phẳng 2.700 đ/kWh cho bãi có công tơ một giá "
                               "(A01-1/4 chưa xác minh thực địa)"),
                "valid_from": "2026-11-01",
            })
    return rows


def code_version(root: Path = ROOT) -> str:
    """git SHA của commit chứa generator; thêm +dirty nếu generator chưa commit."""
    try:
        sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
        dirty = subprocess.check_output(
            ["git", "-C", str(root), "status", "--porcelain", "--", GENERATOR_FILE,
             "scripts/generate_100k_data.py"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return f"{sha}+dirty" if dirty else sha


def generate_benchmark_suite(data_dir: Path = DATA_DIR, out_dir: Path | None = None,
                             version: str | None = None,
                             only: Iterable[str] | None = None) -> dict:
    """Sinh toàn bộ kịch bản + biểu giá FLAT + manifest.json vào ``out_dir``."""
    out_dir = out_dir or data_dir / "benchmark"
    catalog = load_catalog(data_dir)
    selected = set(only) if only is not None else None
    entries = []
    for name, kind, profile, ratio, seed, lot in scenario_plan():
        if selected is not None and name not in selected:
            continue
        rows, meta = generate_scenario(catalog, name, kind, profile, ratio, seed, lot)
        path = out_dir / f"{name}.csv"
        write_csv(path, rows)
        entries.append({"file": f"data/benchmark/{name}.csv", "sha256": file_sha256(path), **meta})

    flat_rows = flat_tariff_rows(catalog)
    flat_path = out_dir / FLAT_TARIFF_FILE
    write_csv(flat_path, flat_rows, flat_rows[0].keys())

    ports_by_cluster: dict[str, dict] = {}
    for station in catalog.stations.values():
        bucket = ports_by_cluster.setdefault(str(station.cluster_id), {"total": 0, "by_connector": {}})
        for connector, count in station.port_count.items():
            bucket["total"] += count
            bucket["by_connector"][connector] = bucket["by_connector"].get(connector, 0) + count
    for bucket in ports_by_cluster.values():
        bucket["by_connector"] = dict(sorted(bucket["by_connector"].items()))

    throughput = data_dir / "scenario_10000_requests.csv"
    generator = ROOT / GENERATOR_FILE
    manifest = {
        "schema_version": 1,
        "title": "Kịch bản benchmark EV-N07 theo tỷ lệ cầu/cung R (MÔ PHỎNG)",
        "data_label": DATA_LABEL,
        "generated_by": "python scripts/generate_100k_data.py --ratio",
        "code_version": version or code_version(),
        "generator_sha256": file_sha256(generator) if generator.exists() else None,
        "simulation_day": SIM_DAY.isoformat(),
        "timezone": "Asia/Ho_Chi_Minh (+07:00)",
        "slot_minutes": 15,
        "eta": ETA,
        "ratio_tolerance": RATIO_TOLERANCE,
        "ratio_definition": (
            "R = Σ energy_needed_kwh / Σ_slot min(grid_limit_kw, Σ trạm mở cửa "
            "min(station_power_kw, Σ kW cổng ACTIVE cùng đầu nối với nhóm xe)) × 0,25 h, "
            "tính riêng từng cụm (bãi Hướng B: riêng trạm bãi) trong cửa sổ của hồ sơ."
        ),
        "assumptions": [
            "Mọi request là dữ liệu MÔ PHỎNG; SOC đến 10–50 %, mục tiêu 70–100 %, eta 0,90.",
            "kWh mỗi request ≤ thời gian đỗ × min(max_kw xe, kW cổng); request nằm trọn trong giờ mở cửa.",
            "max_session_minutes không áp vào kịch bản benchmark (AI Engine không dùng trường này).",
            "R chỉ đo theo năng lượng; số cổng có thể ràng buộc trước (xem peak_concurrent_requests_by_connector).",
            "Hot-spot chỉ sinh request ở cụm 1.",
            "Biểu giá FLAT 2.700 đ/kWh là GIẢ ĐỊNH (A01-1/4 chưa xác minh thực địa).",
        ],
        "catalog": {
            f"data/{name}": file_sha256(data_dir / name) for name in CATALOG_FILES
        },
        "tariff_variants": {
            "TOU": {
                "file": "data/tariff_window_cleaned.csv",
                "sha256": file_sha256(data_dir / "tariff_window_cleaned.csv"),
                "label": "Biểu giá TOU EVN (giờ theo QĐ 963 bản gốc, giá theo QĐ 2892 qua báo chí)",
            },
            "FLAT": {
                "file": f"data/benchmark/{FLAT_TARIFF_FILE}",
                "sha256": file_sha256(flat_path),
                "price_vnd_kwh": FLAT_PRICE_VND_KWH,
                "label": "GIẢ ĐỊNH: giá phẳng cho bãi có công tơ một giá",
            },
        },
        "ports_by_cluster": dict(sorted(ports_by_cluster.items())),
        "throughput": {
            "file": "data/scenario_10000_requests.csv",
            "sha256": file_sha256(throughput) if throughput.exists() else None,
            "purpose": "LLF_THROUGHPUT_ONLY",
            "note": "Chỉ đo thông lượng, không dùng so chất lượng điều phối.",
        },
        "scenarios": entries,
    }
    (out_dir / "manifest.json").write_bytes(
        (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    )
    return manifest
