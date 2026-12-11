"""Kịch bản benchmark EV-N07 theo tỷ lệ cầu/cung R (scripts/benchmark_scenarios.py).

Dữ liệu MÔ PHỎNG; manifest data/benchmark/manifest.json phải khớp SHA-256 từng file và
catalog hiện tại. Đổi catalog/generator thì chạy lại: python scripts/generate_100k_data.py --ratio
"""

import csv
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from scripts import benchmark_scenarios as bs
from scripts import generate_100k_data

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "data" / "benchmark" / "manifest.json"
REGENERATE = "chạy lại: python scripts/generate_100k_data.py --ratio"


@pytest.fixture(scope="module")
def catalog():
    return bs.load_catalog()


@pytest.fixture(scope="module")
def manifest():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _station(station_id, power_kw, is_24h, open_minute, close_minute, port_kw):
    return bs.Station(
        station_id=station_id,
        cluster_id=1,
        power_kw=power_kw,
        is_24h=is_24h,
        open_minute=open_minute,
        close_minute=close_minute,
        port_kw=port_kw,
        port_count={connector: 1 for connector in port_kw},
        port_rate_kw=dict(port_kw),
    )


def test_capacity_counts_only_open_slots_station_cap_and_compatible_ports():
    always = _station(1, 4.0, True, 0, 1440, {"CCS2": 50.0})
    daytime = _station(2, 8.0, False, 6 * 60, 22 * 60, {"CCS2": 5.0, "Type2": 22.0})
    overnight = bs.PROFILES["OVERNIGHT"]  # 18:00 → 08:00: 24 slot trạm 2 mở, 32 slot đóng

    assert bs.capacity_kwh([always, daytime], 100.0, overnight, {"CCS2"}) == pytest.approx(
        (32 * 4.0 + 24 * (4.0 + 5.0)) * bs.SLOT_HOURS
    )
    # Type2 tương thích thì trạm 2 bị trần trạm 8 kW chặn; trần cụm 6 kW chặn mọi slot.
    assert bs.capacity_kwh([always, daytime], 100.0, overnight, {"CCS2", "Type2"}) == pytest.approx(
        (32 * 4.0 + 24 * (4.0 + 8.0)) * bs.SLOT_HOURS
    )
    assert bs.capacity_kwh([always, daytime], 6.0, overnight, {"CCS2"}) == pytest.approx(
        (32 * 4.0 + 24 * 6.0) * bs.SLOT_HOURS
    )


def test_station_hours_handle_closing_and_overnight_wrap():
    day = _station(1, 10.0, False, 6 * 60, 22 * 60, {"CCS2": 10.0})
    wrap = _station(2, 10.0, False, 22 * 60, 6 * 60, {"CCS2": 10.0})
    at = lambda hour, minute=0: datetime(2026, 11, 18, hour, minute, tzinfo=bs.LOCAL_TZ)  # noqa: E731

    assert day.open_slot(at(21, 45)) and not day.open_slot(at(22, 0)) and not day.open_slot(at(5, 45))
    assert wrap.open_slot(at(23)) and wrap.open_slot(at(5, 45)) and not wrap.open_slot(at(6))
    assert not day.open_during(at(21), at(22, 15))


def _check_rows(rows, profile_name, catalog):
    profile = bs.PROFILES[profile_name]
    base = datetime(2026, 11, 18, tzinfo=bs.LOCAL_TZ)
    assert len({row["vehicle_id"] for row in rows}) == len(rows), "một xe chỉ có một request"
    for row in rows:
        arrival = datetime.fromisoformat(row["arrival_time"])
        departure = datetime.fromisoformat(row["departure_time"])
        assert base + profile.arrival[0] <= arrival < base + profile.arrival[1]
        if profile.departure:
            assert base + profile.departure[0] <= departure <= base + profile.departure[1]
        else:
            assert timedelta(minutes=60) <= departure - arrival <= timedelta(minutes=180)
        assert arrival.minute % 15 == 0 and departure.minute % 15 == 0
        station = catalog.stations[row["station_id"]]
        assert station.cluster_id == row["cluster_id"]
        assert station.open_during(arrival, departure), "request nằm trọn trong giờ mở cửa"
        assert row["connector_type"] in station.port_kw
        soc_now, soc_target = float(row["soc_now"]), float(row["soc_target"])
        battery = float(row["battery_kwh_snapshot"])
        energy = float(row["energy_needed_kwh"])
        assert 0 <= soc_now < soc_target <= 100
        assert energy == pytest.approx((soc_target - soc_now) / 100 * battery / bs.ETA, abs=1e-3)
        rate = min(float(row["max_kw_snapshot"]), station.port_rate_kw[row["connector_type"]])
        dwell_hours = (departure - arrival).total_seconds() / 3600
        assert energy <= dwell_hours * rate + 1e-9, "kWh không vượt thời gian đỗ × công suất"
        if row["vehicle_type"] == "MOTORBIKE":
            assert energy <= battery / bs.ETA


@pytest.mark.parametrize("profile_name", bs.MATRIX_PROFILES)
def test_ratio_scenario_hits_target_within_tolerance(catalog, profile_name):
    rows, meta = bs.generate_scenario(catalog, "t", "RATIO_MATRIX", profile_name, 0.8, 42)

    _check_rows(rows, profile_name, catalog)
    expected_clusters = {"1"} if profile_name == "HOTSPOT" else {"1", "2"}
    assert set(meta["clusters"]) == expected_clusters
    assert {str(row["cluster_id"]) for row in rows} == expected_clusters
    for cluster, scope in meta["clusters"].items():
        members = [s for s in catalog.stations.values() if str(s.cluster_id) == cluster]
        capacity = bs.capacity_kwh(members, catalog.grid_limit_kw[int(cluster)],
                                   bs.PROFILES[profile_name], {"CCS2", "AC_HOME"})
        demand = sum(float(row["energy_needed_kwh"]) for row in rows if str(row["cluster_id"]) == cluster)
        assert scope["capacity_kwh"] == pytest.approx(capacity)
        assert demand / capacity == pytest.approx(0.8, rel=bs.RATIO_TOLERANCE)
    assert {row["vehicle_type"] for row in rows} == {"CAR", "MOTORBIKE"}


def test_lot_scenario_stays_on_lot_with_cars_on_type2_and_motorbikes(catalog):
    rows, meta = bs.generate_scenario(catalog, "lot", "LOT_HUONG_B", "WORKPLACE", 1.0, 42, 901)

    _check_rows(rows, "WORKPLACE", catalog)
    assert {row["station_id"] for row in rows} == {901}
    assert {row["vehicle_type"] for row in rows} == {"CAR", "MOTORBIKE"}
    assert {row["connector_type"] for row in rows} <= {"Type2", "AC_HOME"}
    for row in rows:
        model = catalog.models[row["model_id"]]
        if row["connector_type"] == "Type2":
            assert model["connector_type"] == "CCS2"
            assert float(row["max_kw_snapshot"]) == float(model["max_ac_kw"])
    scope = meta["clusters"]["1"]
    # Trần bãi 80 kW × 11 h cửa sổ Workplace (06:00–22:00 bao trọn 07:00–18:00).
    assert scope["capacity_kwh"] == pytest.approx(80.0 * 11)
    assert scope["actual_ratio"] == pytest.approx(1.0, rel=bs.RATIO_TOLERANCE)


def test_same_seed_reproduces_and_other_seed_differs(catalog):
    first, _ = bs.generate_scenario(catalog, "a", "SEED_REPEAT", "HOTSPOT", 1.0, 43)
    again, _ = bs.generate_scenario(catalog, "a", "SEED_REPEAT", "HOTSPOT", 1.0, 43)
    other, _ = bs.generate_scenario(catalog, "a", "SEED_REPEAT", "HOTSPOT", 1.0, 44)

    assert first == again
    assert first != other


def test_legacy_scenarios_skip_small_batteries_and_use_24h_stations(catalog):
    models = catalog.models
    assert not generate_100k_data.can_request_min_energy(models[10])  # xe máy 3,5 kWh
    assert not generate_100k_data.can_request_min_energy(models[19])  # Wuling 13,9 kWh
    assert generate_100k_data.can_request_min_energy(models[1])  # VF 3 18,64 kWh

    for count in generate_100k_data.SCENARIOS:
        with (ROOT / "data" / f"scenario_{count}_requests.csv").open(encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == count
        for row in rows:
            assert 15.0 <= float(row["energy_needed_kwh"]) <= 40.0
            assert catalog.stations[int(row["station_id"])].is_24h
            assert row["connector_type"] in catalog.stations[int(row["station_id"])].port_kw


def test_manifest_lists_full_matrix_with_matching_hashes(manifest):
    kinds = {}
    for entry in manifest["scenarios"]:
        kinds.setdefault(entry["kind"], set()).add((entry["profile"], entry["target_ratio"], entry["seed"]))
        path = ROOT / entry["file"]
        assert bs.file_sha256(path) == entry["sha256"], f"{entry['file']} đổi; {REGENERATE}"
        with path.open(encoding="utf-8") as handle:
            assert sum(1 for _ in handle) - 1 == entry["request_count"]
        for cluster, scope in entry["clusters"].items():
            assert scope["actual_ratio"] == pytest.approx(entry["target_ratio"], rel=bs.RATIO_TOLERANCE), cluster
    assert kinds["RATIO_MATRIX"] == {
        (profile, ratio, 42) for profile in bs.MATRIX_PROFILES for ratio in bs.MATRIX_RATIOS
    }
    assert kinds["SEED_REPEAT"] == {
        (profile, 1.0, seed) for profile in bs.MATRIX_PROFILES for seed in (43, 44)
    }
    assert kinds["LOT_HUONG_B"] == {
        ("WORKPLACE", 0.8, 42), ("WORKPLACE", 1.0, 42), ("OVERNIGHT", 0.8, 42), ("OVERNIGHT", 1.0, 42)
    }
    assert re.fullmatch(r"[0-9a-f]{40}", manifest["code_version"]), "code_version là git SHA sạch"
    assert manifest["data_label"] == "SIMULATED"


def test_manifest_matches_current_catalog_and_tariffs(manifest):
    for path, digest in manifest["catalog"].items():
        assert bs.file_sha256(ROOT / path) == digest, f"{path} đổi sau khi sinh kịch bản; {REGENERATE}"
    for variant in ("TOU", "FLAT"):
        item = manifest["tariff_variants"][variant]
        assert bs.file_sha256(ROOT / item["file"]) == item["sha256"]
    assert manifest["tariff_variants"]["FLAT"]["price_vnd_kwh"] == 2700
    with (ROOT / manifest["tariff_variants"]["FLAT"]["file"]).open(encoding="utf-8") as handle:
        assert {row["price_vnd_kwh"] for row in csv.DictReader(handle)} == {"2700"}
    throughput = manifest["throughput"]
    assert throughput["purpose"] == "LLF_THROUGHPUT_ONLY"
    assert bs.file_sha256(ROOT / throughput["file"]) == throughput["sha256"]
    assert {cluster: item["total"] for cluster, item in manifest["ports_by_cluster"].items()} == {
        "1": 289, "2": 189,
    }


def test_manifest_scenarios_regenerate_byte_for_byte(manifest, tmp_path):
    names = ["hotspot_r080_s42", "lot904_overnight_r080_s42"]
    fresh = bs.generate_benchmark_suite(out_dir=tmp_path, version="test", only=names)
    committed = {entry["name"]: entry for entry in manifest["scenarios"]}

    assert [entry["name"] for entry in fresh["scenarios"]] == names
    for entry in fresh["scenarios"]:
        assert entry["sha256"] == committed[entry["name"]]["sha256"], REGENERATE
        assert entry["clusters"] == committed[entry["name"]]["clusters"]
