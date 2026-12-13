"""Lịch sử request + check-in MÔ PHỎNG để huấn luyện model dự báo lượt (EV-N08).

Sinh 56–90 ngày request theo 3 hồ sơ (Overnight, Workplace, Hot-spot) cho mọi cụm có trạm
ACTIVE trong catalog; ngày thường/cuối tuần/ngày lễ (EV_VN_HOLIDAYS) có số lượt và tỷ lệ
hồ sơ khác nhau; 5–10 % NO_SHOW; xe đến trễ 0–30 phút. Mỗi request có tối đa một
charging_session (is_simulated = TRUE) bắt đầu lúc check-in, nên pipeline đếm đúng một lượt
theo giờ phiên đầu tiên. Request gắn simulation_scenario "FORECAST_HISTORY_SIM".

Mọi tham số (lượt/ngày, hệ số ngày, tỷ lệ hồ sơ) là GIẢ ĐỊNH, ghi vào config_json.
Chạy lại được: xóa request/phiên cũ của kịch bản rồi nạp lại trong một transaction.

    python scripts/generate_checkin_history.py --days 90 --end 2026-12-11
    python -m backend.forecast_pipeline --all --train --include-simulated \
        --history-days 90 --now 2026-12-11T00:00:00+07:00
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import random
import sys
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.benchmark_scenarios import (  # noqa: E402
    ETA,
    LOCAL_TZ,
    PROFILES,
    SLOT,
    SOC_NOW_RANGE,
    SOC_TARGET_MIN,
    Catalog,
    Profile,
    Station,
    VehicleSpec,
    load_catalog,
    vehicle_spec,
)

DATA_DIR = ROOT / "data"
SCENARIO_NAME = "FORECAST_HISTORY_SIM"
DATA_LABEL = "SIMULATED"
SEED = 42
MIN_DAYS, MAX_DAYS, DEFAULT_DAYS = 56, 90, 90
VEHICLE_POOL = 6000
# Xe có chỉ số < 90.000 trong vehicle_100k.csv có biển số không trùng (generate_100k_data dùng i % 90000).
UNIQUE_PLATE_VEHICLE_LIMIT = 100000 + 89999
# GIẢ ĐỊNH: số request/ngày thường theo cụm (cụm không có trong bảng dùng DEFAULT_DAILY).
BASE_DAILY = {1: 160, 2: 100}
DEFAULT_DAILY = 60
DAY_FACTOR = {"WEEKDAY": 1.0, "WEEKEND": 0.8, "HOLIDAY": 0.6}
PROFILE_MIX = {
    "WEEKDAY": {"WORKPLACE": 0.40, "OVERNIGHT": 0.30, "HOTSPOT": 0.30},
    "WEEKEND": {"WORKPLACE": 0.10, "OVERNIGHT": 0.40, "HOTSPOT": 0.50},
    "HOLIDAY": {"WORKPLACE": 0.05, "OVERNIGHT": 0.45, "HOTSPOT": 0.50},
}
HOTSPOT_CLUSTER, HOTSPOT_BOOST = 1, 1.5
NO_SHOW_RATE = (0.05, 0.10)
LATE_MINUTES = (0, 30)
LEAD_HOURS = (0.5, 24.0)


@dataclass
class History:
    users: dict[int, dict] = field(default_factory=dict)
    vehicles: dict[int, dict] = field(default_factory=dict)
    requests: list[dict] = field(default_factory=list)
    sessions: list[dict] = field(default_factory=list)
    config: dict = field(default_factory=dict)

    def checkins_by_cluster_hour(self) -> Counter:
        cluster_of = {row["request_id"]: row["cluster_id"] for row in self.requests}
        counts: Counter = Counter()
        for session in self.sessions:
            hour = session["start_time"].replace(minute=0, second=0, microsecond=0)
            counts[(cluster_of[session["request_id"]], hour)] += 1
        return counts


def holidays_from_env(value: str | None = None) -> set[date]:
    raw = os.environ.get("EV_VN_HOLIDAYS", "") if value is None else value
    return {date.fromisoformat(item.strip()) for item in raw.split(",") if item.strip()}


def day_type(day: date, holidays: set[date]) -> str:
    """Cùng cách phân loại với ai_engine.forecast: lễ > cuối tuần (thứ Bảy, Chủ nhật)."""
    if day in holidays:
        return "HOLIDAY"
    return "WEEKEND" if day.weekday() >= 5 else "WEEKDAY"


def _poisson(rng: random.Random, lam: float) -> int:
    """Poisson xấp xỉ chuẩn (λ lớn), làm tròn, không âm."""
    return max(0, round(rng.gauss(lam, math.sqrt(lam))))


def _weighted(rng: random.Random, weights: dict[str, float]) -> str:
    pick = rng.random() * sum(weights.values())
    for key, weight in weights.items():
        pick -= weight
        if pick < 0:
            return key
    return key


def _sample_times(profile: Profile, day: date, rng: random.Random) -> tuple[datetime, datetime]:
    base = datetime.combine(day, time(), LOCAL_TZ)
    start, end = profile.arrival
    arrival = base + start + SLOT * rng.randrange(int((end - start) / SLOT))
    if profile.departure is not None:
        low, high = profile.departure
        departure = base + low + SLOT * rng.randrange(int((high - low) / SLOT) + 1)
    else:
        low, high = profile.dwell_minutes
        departure = arrival + SLOT * rng.randint(low // 15, high // 15)
    return arrival, departure


def _floor(value: float, digits: int) -> float:
    scale = 10 ** digits
    return math.floor(value * scale + 1e-9) / scale


def _tariff_book(path: Path) -> dict[tuple[int, str], list[tuple[int, int, float]]]:
    book: dict[tuple[int, str], list[tuple[int, int, float]]] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            start = sum(int(part) * unit for part, unit in zip(row["start_time"].split(":"), (60, 1)))
            end = sum(int(part) * unit for part, unit in zip(row["end_time"].split(":"), (60, 1)))
            book.setdefault((int(row["cluster_id"]), row["day_type"]), []).append(
                (start, end, float(row["price_vnd_kwh"])))
    return book


def _price(book: dict, cluster_id: int, moment: datetime) -> float:
    kind = "SUNDAY" if moment.weekday() == 6 else "MON_SAT"
    minute = moment.hour * 60 + moment.minute
    for start, end, price in book.get((cluster_id, kind), ()):
        if start <= minute < end:
            return price
    raise ValueError(f"Thiếu biểu giá cụm {cluster_id} lúc {moment.isoformat()}")


def _read_rows(path: Path, limit_ids: set[int], key: str) -> dict[int, dict]:
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if int(row[key]) in limit_ids:
                rows[int(row[key])] = row
    return rows


class PortBook:
    """Cổng bận tới hết phiên; không cho hai phiên chồng nhau trên một cổng."""

    def __init__(self, ports: dict[int, list[tuple[int, str, float]]]):
        self.ports = ports  # station_id -> [(port_id, connector, max_kw)]
        self.busy_until: dict[int, datetime] = {}

    def take(self, rng: random.Random, station_id: int, connector: str, start: datetime,
             end: datetime) -> int | None:
        free = [port_id for port_id, kind, _kw in self.ports.get(station_id, ())
                if kind == connector and self.busy_until.get(port_id, start) <= start]
        if not free:
            return None
        port_id = free[rng.randrange(len(free))]
        self.busy_until[port_id] = end
        return port_id


def _load_ports(data_dir: Path) -> dict[int, list[tuple[int, str, float]]]:
    ports: dict[int, list[tuple[int, str, float]]] = {}
    with (data_dir / "port_cleaned.csv").open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["status"] == "ACTIVE":
                ports.setdefault(int(row["station_id"]), []).append(
                    (int(row["port_id"]), row["connector_type"], float(row["max_power_kw"])))
    return ports


def _service_fees(data_dir: Path) -> dict[int, float]:
    with (data_dir / "charging_station_cleaned.csv").open(encoding="utf-8-sig", newline="") as handle:
        return {int(row["station_id"]): float(row["service_fee_vnd"] or 0) for row in csv.DictReader(handle)}


def generate_history(end_day: date, days: int = DEFAULT_DAYS, seed: int = SEED,
                     holidays: set[date] | None = None, data_dir: Path = DATA_DIR,
                     catalog: Catalog | None = None) -> History:
    """Sinh lịch sử trong [end_day − days, end_day) (giờ Việt Nam); không đụng DB."""
    if not MIN_DAYS <= days <= MAX_DAYS:
        raise ValueError(f"Số ngày phải trong {MIN_DAYS}–{MAX_DAYS}, nhận {days}")
    holidays = set(holidays or ())
    rng = random.Random(seed)
    catalog = catalog or load_catalog(data_dir)
    book = _tariff_book(data_dir / "tariff_window_cleaned.csv")
    fees = _service_fees(data_dir)
    ports = PortBook(_load_ports(data_dir))
    candidates = [vehicle for vehicle in catalog.vehicles if vehicle[0] <= UNIQUE_PLATE_VEHICLE_LIMIT]
    pool: list[VehicleSpec] = []
    for vehicle in rng.sample(candidates, min(VEHICLE_POOL, len(candidates))):
        spec = vehicle_spec(catalog, vehicle, ac_via_type2=False)
        if spec is not None:
            pool.append(spec)
    vehicle_free_at: dict[int, datetime] = {}
    clusters = sorted({station.cluster_id for station in catalog.stations.values()})
    stations_by_cluster = {c: [s for s in catalog.stations.values() if s.cluster_id == c] for c in clusters}
    history = History()
    start_day = end_day - timedelta(days=days)
    counts = Counter()

    for offset in range(days):
        day = start_day + timedelta(days=offset)
        kind = day_type(day, holidays)
        for cluster_id in clusters:
            mix = dict(PROFILE_MIX[kind])
            if cluster_id == HOTSPOT_CLUSTER:
                mix["HOTSPOT"] *= HOTSPOT_BOOST
            no_show_rate = rng.uniform(*NO_SHOW_RATE)
            target = _poisson(rng, BASE_DAILY.get(cluster_id, DEFAULT_DAILY) * DAY_FACTOR[kind])
            for _ in range(target):
                draft = _draw(rng, pool, vehicle_free_at, PROFILES[_weighted(rng, mix)], day,
                              stations_by_cluster[cluster_id])
                if draft is None:
                    counts["skipped"] += 1
                    continue
                _append(history, rng, draft, ports, book, fees, no_show_rate, counts)

    history.config = {
        "data_label": DATA_LABEL,
        "seed": seed,
        "start_day": start_day.isoformat(),
        "end_day_exclusive": end_day.isoformat(),
        "days": days,
        "holidays": sorted(d.isoformat() for d in holidays if start_day <= d < end_day),
        "base_daily_requests": {str(k): v for k, v in BASE_DAILY.items()} | {"default": DEFAULT_DAILY},
        "day_factor": DAY_FACTOR,
        "profile_mix": PROFILE_MIX,
        "hotspot_boost": {"cluster_id": HOTSPOT_CLUSTER, "factor": HOTSPOT_BOOST},
        "no_show_rate": list(NO_SHOW_RATE),
        "late_minutes": list(LATE_MINUTES),
        "vehicle_pool": len(pool),
        "counts": dict(sorted(counts.items())),
        "note": "Mọi tham số là GIẢ ĐỊNH để có dữ liệu huấn luyện; không phải số đo thật.",
    }
    _attach_people(history, data_dir)
    return history


def _draw(rng: random.Random, pool: list[VehicleSpec], free_at: dict[int, datetime], profile: Profile,
          day: date, stations: list[Station]) -> dict | None:
    for _ in range(50):
        spec = pool[rng.randrange(len(pool))]
        arrival, departure = _sample_times(profile, day, rng)
        if free_at.get(spec.vehicle_id, arrival) > arrival:
            continue
        eligible = [s for s in stations if spec.connector in s.port_kw and s.open_during(arrival, departure)]
        if not eligible:
            continue
        free_at[spec.vehicle_id] = departure
        # Trạm nhiều cổng cùng đầu nối được chọn nhiều hơn; hết cổng thì xe sang trạm khác trong cụm.
        first = _weighted_station(rng, eligible, spec.connector)
        others = [s for s in eligible if s is not first]
        rng.shuffle(others)
        return {"spec": spec, "profile": profile.name, "arrival": arrival, "departure": departure,
                "stations": [first, *others]}
    return None


def _weighted_station(rng: random.Random, stations: list[Station], connector: str) -> Station:
    pick = rng.random() * sum(s.port_count[connector] for s in stations)
    for station in stations:
        pick -= station.port_count[connector]
        if pick < 0:
            return station
    return stations[-1]


def _append(history: History, rng: random.Random, draft: dict, ports: PortBook, book: dict,
            fees: dict[int, float], no_show_rate: float, counts: Counter) -> None:
    spec: VehicleSpec = draft["spec"]
    station: Station = draft["stations"][0]
    arrival, departure = draft["arrival"], draft["departure"]
    rate = min(spec.max_kw, station.port_rate_kw[spec.connector])
    soc_now = round(rng.uniform(*SOC_NOW_RANGE), 2)
    soc_target = round(rng.uniform(max(SOC_TARGET_MIN, soc_now + 10.0), 100.0), 2)
    cap = (departure - arrival).total_seconds() / 3600 * rate
    if (soc_target - soc_now) / 100 * spec.battery_kwh / ETA > cap:
        soc_target = _floor(soc_now + cap * ETA / spec.battery_kwh * 100, 2)
    energy = _floor((soc_target - soc_now) / 100 * spec.battery_kwh / ETA, 4)
    request_id = len(history.requests) + 1
    request = {
        "request_id": request_id, "user_id": spec.user_id, "vehicle_id": spec.vehicle_id,
        "cluster_id": station.cluster_id, "station_id": station.station_id,
        "arrival_time": arrival, "departure_time": departure, "soc_now": soc_now, "soc_target": soc_target,
        "battery_kwh_snapshot": spec.battery_kwh, "max_kw_snapshot": spec.max_kw, "eta": ETA,
        "energy_needed_kwh": energy, "status": "NO_SHOW", "behavior_profile": draft["profile"],
        "created_at": arrival - timedelta(hours=rng.uniform(*LEAD_HOURS)),
    }
    history.requests.append(request)
    if rng.random() < no_show_rate:
        counts["no_show"] += 1
        return
    checkin = arrival + timedelta(minutes=rng.randint(*LATE_MINUTES))
    port_id = None
    for candidate in draft["stations"]:
        rate = min(spec.max_kw, candidate.port_rate_kw[spec.connector])
        end = min(checkin + timedelta(hours=energy / rate), departure)
        port_id = ports.take(rng, candidate.station_id, spec.connector, checkin, end)
        if port_id is not None:
            if candidate is not station:
                counts["moved_station"] += 1
                station = candidate
                request["station_id"] = station.station_id
            break
    if port_id is None:
        request["status"] = "FAILED"
        counts["no_free_port"] += 1
        return
    delivered = min(energy, round(rate * (end - checkin).total_seconds() / 3600, 6))
    cost = round(delivered * _price(book, station.cluster_id, checkin), 2)
    service = round(fees.get(station.station_id, 0.0), 2)
    request["status"] = "DONE"
    counts["checked_in"] += 1
    history.sessions.append({
        "request_id": request_id, "port_id": port_id, "start_time": checkin, "end_time": end,
        "energy_kwh": delivered,
        "soc_start": soc_now,
        "soc_end": min(100.0, round(soc_now + delivered * ETA / spec.battery_kwh * 100, 2)),
        "cost_energy_vnd": cost, "cost_service_vnd": service, "total_vnd": round(cost + service, 2),
        "stop_reason": "ENERGY_DELIVERED" if delivered >= energy - 1e-6 else "DEPARTURE_REACHED",
        "status": "COMPLETED", "is_simulated": True,
    })


def _attach_people(history: History, data_dir: Path) -> None:
    vehicle_ids = {row["vehicle_id"] for row in history.requests}
    user_ids = {row["user_id"] for row in history.requests}
    history.vehicles = _read_rows(data_dir / "vehicle_100k.csv", vehicle_ids, "vehicle_id")
    history.users = _read_rows(data_dir / "app_user_100k.csv", user_ids, "user_id")
    missing = (vehicle_ids - set(history.vehicles)) | (user_ids - set(history.users))
    if missing:
        raise ValueError(f"Thiếu {len(missing)} user/xe trong CSV 100k")


# ---------------------------------------------------------------------------- nạp DB

REQUEST_COLUMNS = ("request_id", "user_id", "vehicle_id", "cluster_id", "station_id", "scenario_id",
                   "arrival_time", "departure_time", "soc_now", "soc_target", "battery_kwh_snapshot",
                   "max_kw_snapshot", "eta", "energy_needed_kwh", "status", "created_at")
SESSION_COLUMNS = ("session_id", "request_id", "port_id", "start_time", "end_time", "energy_kwh",
                   "soc_start", "soc_end", "cost_energy_vnd", "cost_service_vnd", "total_vnd",
                   "stop_reason", "status", "is_simulated")


def _copy(cursor, table: str, columns: tuple[str, ...], rows: list[dict]) -> None:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow([_cell(row[column]) for column in columns])
    buffer.seek(0)
    cursor.copy_expert(f"COPY {table} ({', '.join(columns)}) FROM STDIN WITH (FORMAT csv)", buffer)


def _cell(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else value


def load_history(cursor, history: History) -> dict:
    """Nạp user/xe cần thiết, xóa lịch sử cũ của kịch bản rồi COPY request + phiên."""
    from backend.migrations import sync_id_sequences

    cursor.execute("SELECT scenario_id FROM simulation_scenario WHERE name = %s ORDER BY scenario_id",
                   (SCENARIO_NAME,))
    found = [row[0] for row in cursor.fetchall()]
    config = json.dumps(history.config, ensure_ascii=False)
    if found:
        scenario_id = found[0]
        cursor.execute("DELETE FROM charging_session WHERE request_id IN "
                       "(SELECT request_id FROM charging_request WHERE scenario_id = %s)", (scenario_id,))
        cursor.execute("DELETE FROM charging_request WHERE scenario_id = %s", (scenario_id,))
        cursor.execute(
            "UPDATE simulation_scenario SET source_type = 'SIMULATED', seed = %s, registry_users = %s, "
            "active_requests = %s, config_json = %s::jsonb WHERE scenario_id = %s",
            (history.config["seed"], len(history.users), len(history.requests), config, scenario_id))
    else:
        cursor.execute(
            "INSERT INTO simulation_scenario (name, source_type, seed, registry_users, active_requests, config_json) "
            "VALUES (%s, 'SIMULATED', %s, %s, %s, %s::jsonb) RETURNING scenario_id",
            (SCENARIO_NAME, history.config["seed"], len(history.users), len(history.requests), config))
        scenario_id = cursor.fetchone()[0]

    cursor.execute("CREATE TEMP TABLE tmp_hist_user (LIKE app_user INCLUDING DEFAULTS) ON COMMIT DROP")
    _copy(cursor, "tmp_hist_user", ("user_id", "role", "full_name", "email", "phone", "reliability_score", "status"),
          list(history.users.values()))
    cursor.execute("INSERT INTO app_user (user_id, role, full_name, email, phone, reliability_score, status) "
                   "SELECT user_id, role, full_name, email, phone, reliability_score, status FROM tmp_hist_user "
                   "ON CONFLICT DO NOTHING")
    cursor.execute("CREATE TEMP TABLE tmp_hist_vehicle (LIKE vehicle INCLUDING DEFAULTS) ON COMMIT DROP")
    _copy(cursor, "tmp_hist_vehicle",
          ("vehicle_id", "user_id", "model_id", "plate_number", "nickname", "default_soc_target", "is_default"),
          list(history.vehicles.values()))
    cursor.execute("INSERT INTO vehicle (vehicle_id, user_id, model_id, plate_number, nickname, "
                   "default_soc_target, is_default) SELECT vehicle_id, user_id, model_id, plate_number, "
                   "nickname, default_soc_target, is_default FROM tmp_hist_vehicle ON CONFLICT DO NOTHING")
    cursor.execute("SELECT count(*) FROM tmp_hist_vehicle t JOIN vehicle v USING (vehicle_id) "
                   "JOIN app_user u ON u.user_id = v.user_id JOIN tmp_hist_user tu ON tu.email = u.email "
                   "WHERE v.user_id = t.user_id")
    matched = cursor.fetchone()[0]
    if matched != len(history.vehicles):
        raise RuntimeError(f"Chỉ khớp {matched}/{len(history.vehicles)} xe với user CSV 100k; "
                           "DB đã có user/xe khác trùng ID, email hoặc biển số.")

    port_ids = _db_port_ids(cursor, history.sessions)
    cursor.execute("SELECT COALESCE(MAX(request_id), 0) FROM charging_request")
    request_base = cursor.fetchone()[0]
    cursor.execute("SELECT COALESCE(MAX(session_id), 0) FROM charging_session")
    session_base = cursor.fetchone()[0]
    requests = [{**row, "request_id": row["request_id"] + request_base, "scenario_id": scenario_id}
                for row in history.requests]
    sessions = [{**row, "session_id": index + session_base, "request_id": row["request_id"] + request_base,
                 "port_id": port_ids[row["port_id"]]}
                for index, row in enumerate(history.sessions, start=1)]
    _copy(cursor, "charging_request", REQUEST_COLUMNS, requests)
    _copy(cursor, "charging_session", SESSION_COLUMNS, sessions)
    sync_id_sequences(cursor, {"app_user": "user_id", "vehicle": "vehicle_id",
                               "charging_request": "request_id", "charging_session": "session_id"})
    return {"scenario_id": scenario_id, "requests": len(requests), "sessions": len(sessions),
            "users": len(history.users), "vehicles": len(history.vehicles)}


def _db_port_ids(cursor, sessions: list[dict], data_dir: Path = DATA_DIR) -> dict[int, int]:
    wanted = {row["port_id"] for row in sessions}
    codes = {
        int(row["port_id"]): (int(row["station_id"]), row["port_code"])
        for row in _read_csv_rows(data_dir / "port_cleaned.csv")
        if int(row["port_id"]) in wanted
    }
    cursor.execute("SELECT station_id, port_code, port_id FROM port WHERE station_id = ANY(%s)",
                   (sorted({station for station, _code in codes.values()}),))
    in_db = {(int(station), code): int(port) for station, code, port in cursor.fetchall()}
    missing = sorted(port for port, key in codes.items() if key not in in_db) + sorted(wanted - set(codes))
    if missing:
        raise RuntimeError(f"Thiếu {len(missing)} cổng của catalog trong DB (ví dụ {missing[:3]}); "
                           "chạy scripts/import_catalog.py trước.")
    return {port: in_db[key] for port, key in codes.items()}


def _read_csv_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def history_loaded(cursor) -> bool:
    cursor.execute(
        "SELECT EXISTS (SELECT 1 FROM charging_request r JOIN simulation_scenario s USING (scenario_id) "
        "WHERE s.name = %s)",
        (SCENARIO_NAME,),
    )
    return bool(cursor.fetchone()[0])


def _db_config() -> dict:
    return {
        "dbname": os.environ.get("POSTGRES_DB", "ev_sharegrid"),
        "user": os.environ.get("POSTGRES_USER", "postgres"),
        "password": os.environ.get("POSTGRES_PASSWORD"),
        "host": os.environ.get("POSTGRES_HOST", "localhost"),
        "port": int(os.environ.get("POSTGRES_PORT", 5432)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sinh lịch sử check-in MÔ PHỎNG cho model dự báo.")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help=f"{MIN_DAYS}–{MAX_DAYS} ngày")
    parser.add_argument("--end", type=date.fromisoformat, default=datetime.now(LOCAL_TZ).date(),
                        help="Ngày kết thúc (không gồm), mặc định hôm nay theo giờ Việt Nam")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--dry-run", action="store_true", help="Chỉ in thống kê, không nạp DB")
    parser.add_argument("--if-missing", action="store_true",
                        help="Bỏ qua nếu DB đã có lịch sử của kịch bản này")
    args = parser.parse_args(argv)
    if args.if_missing and not args.dry_run:
        import psycopg2

        with closing(psycopg2.connect(**_db_config())) as conn, conn.cursor() as cursor:
            if history_loaded(cursor):
                print(f"{SCENARIO_NAME}: đã có lịch sử trong DB, bỏ qua.")
                return 0
    history = generate_history(args.end, args.days, args.seed, holidays_from_env())
    counts = history.config["counts"]
    by_cluster = Counter(row["cluster_id"] for row in history.requests)
    print(f"{SCENARIO_NAME}: {history.config['start_day']} → {history.config['end_day_exclusive']} "
          f"({args.days} ngày), {len(history.requests)} request, {len(history.sessions)} phiên mô phỏng, "
          f"NO_SHOW {counts.get('no_show', 0)}, hết cổng {counts.get('no_free_port', 0)}; "
          f"theo cụm {dict(sorted(by_cluster.items()))}")
    if args.dry_run:
        return 0
    import psycopg2

    with closing(psycopg2.connect(**_db_config())) as conn, conn, conn.cursor() as cursor:
        loaded = load_history(cursor, history)
    print(f"Đã nạp: {loaded}")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
