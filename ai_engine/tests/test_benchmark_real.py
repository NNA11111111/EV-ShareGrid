import csv
from datetime import datetime

from ai_engine.scripts.benchmark_real import LOCAL_TZ, ROOT, tariffs_for


def test_benchmark_tariffs_cover_saturday_peak_and_sunday():
    with (ROOT / "data" / "tariff_window_cleaned.csv").open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    start = datetime(2026, 11, 21, 17, 30, tzinfo=LOCAL_TZ)
    end = datetime(2026, 11, 22, 22, 30, tzinfo=LOCAL_TZ)
    windows = tariffs_for(1, "evn_tou_1620_2700_4212_vnd_kwh", start, end, rows)
    assert [window["price_vnd_kwh"] for window in windows] == [4212, 2700, 1620, 2700]
    assert windows[1]["end_time"] == windows[2]["start_time"] == "2026-11-22T00:00:00+07:00"


import json  # noqa: E402
import shutil  # noqa: E402

import pytest  # noqa: E402

from ai_engine.schemas import OptimizeRequest  # noqa: E402
from ai_engine.scripts import benchmark_real as bench  # noqa: E402


def _station(open_time, close_time, is_24h="False"):
    return {"station_id": "1", "station_power_kw": "10", "is_24h": is_24h,
            "open_time": open_time, "close_time": close_time}


def test_daytime_station_sends_daily_open_intervals_inside_horizon():
    start = datetime(2026, 11, 18, 18, tzinfo=LOCAL_TZ)
    end = datetime(2026, 11, 19, 8, tzinfo=LOCAL_TZ)
    hours = bench.station_hours(_station("06:00", "22:00"), start, end)
    assert hours == {"open_intervals": [
        {"start_time": "2026-11-18T18:00:00+07:00", "end_time": "2026-11-18T22:00:00+07:00"},
        {"start_time": "2026-11-19T06:00:00+07:00", "end_time": "2026-11-19T08:00:00+07:00"},
    ]}


def test_overnight_and_24h_stations():
    start = datetime(2026, 11, 18, 20, tzinfo=LOCAL_TZ)
    end = datetime(2026, 11, 19, 8, tzinfo=LOCAL_TZ)
    assert bench.station_hours(_station("22:00", "06:00"), start, end)["open_intervals"] == [
        {"start_time": "2026-11-18T22:00:00+07:00", "end_time": "2026-11-19T06:00:00+07:00"}]
    assert bench.station_hours(_station("00:00", "23:59", "True"), start, end) == {
        "open_time": "2026-11-18T20:00:00+07:00", "close_time": "2026-11-19T08:00:00+07:00"}
    # Đóng suốt horizon: danh sách rỗng, schema Station vẫn nhận.
    assert bench.station_hours(_station("06:00", "08:00"), start,
                               datetime(2026, 11, 18, 23, tzinfo=LOCAL_TZ)) == {"open_intervals": []}


def test_manifest_hash_mismatch_stops(tmp_path):
    manifest = json.loads(bench.MANIFEST.read_text(encoding="utf-8"))
    entry = manifest["scenarios"][0]
    target = tmp_path / entry["file"]
    target.parent.mkdir(parents=True)
    shutil.copy(ROOT / entry["file"], target)
    target.write_text(target.read_text(encoding="utf-8") + "x\n", encoding="utf-8")
    manifest = {**manifest, "scenarios": [entry], "catalog": {}, "tariff_variants": {}}
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        bench.load_manifest(path, tmp_path)


@pytest.fixture(scope="module")
def manifest_tables():
    manifest = bench.load_manifest()
    return manifest, bench.load_tables(ROOT, manifest)


def test_lot_snapshot_keeps_lot_station_and_type2_cars(manifest_tables):
    manifest, tables = manifest_tables
    entry = next(e for e in manifest["scenarios"] if e["name"] == "lot901_workplace_r080_s42")
    snapshots, info = bench.manifest_snapshots(entry, tables)
    assert list(snapshots) == ["1"]
    snapshot = snapshots["1"]
    assert [s["station_id"] for s in snapshot["stations"]] == [901]
    assert snapshot["stations"][0]["open_intervals"] == [
        {"start_time": "2026-11-18T07:00:00+07:00", "end_time": "2026-11-18T18:00:00+07:00"}]
    assert {r["connector_type"] for r in snapshot["requests"]} == {"Type2", "AC_HOME"}
    assert info["requests_by_cluster"] == {"1": entry["request_count"]}
    start = datetime.fromisoformat(snapshot["snapshot_time"])
    snapshot["tariffs"] = tariffs_for(1, "FLAT", start, start + snapshot["horizon_slots"] * bench.SLOT,
                                      tables["tariffs"]["FLAT"])
    assert {t["price_vnd_kwh"] for t in snapshot["tariffs"]} == {2700.0}
    OptimizeRequest.model_validate(snapshot)


def test_cluster_snapshot_sends_all_active_stations_with_hours(manifest_tables):
    manifest, tables = manifest_tables
    entry = next(e for e in manifest["scenarios"] if e["name"] == "overnight_r050_s42")
    snapshots, _info = bench.manifest_snapshots(entry, tables)
    stations = {s["station_id"]: s for s in snapshots["1"]["stations"]}
    assert {901, 902, 2, 3} <= set(stations)
    assert "open_intervals" in stations[901] and "open_time" in stations[2]
    assert snapshots["1"]["horizon_slots"] == 56
    snapshots["1"]["tariffs"] = tariffs_for(1, "TOU", datetime.fromisoformat(snapshots["1"]["snapshot_time"]),
                                            datetime(2026, 11, 19, 8, tzinfo=LOCAL_TZ), tables["tariffs"]["TOU"])
    OptimizeRequest.model_validate(snapshots["1"])
