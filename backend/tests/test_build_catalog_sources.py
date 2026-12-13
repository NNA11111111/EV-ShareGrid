"""Kết quả tra Đợt 2–3 (11/12/2026) trong SURVEY_RAW và quy tắc số xe của DEMO_SEED.

CSV tra cứu `data/catalog/tra_cuu_dot2_dot3_2026-12-11.csv` là đầu vào của
`scripts/build_catalog_sources.py`; các file `data/catalog/survey_raw_*.csv` đã commit phải khớp nó.
10 trạm Đợt 2–3 đủ điều kiện được kích hoạt (12/12/2026, sau benchmark EV-N07) bằng cấu hình cổng DEMO_SEED;
các trạm còn lại vẫn PENDING. `port_cleaned.csv` đã commit phải khớp kết quả sinh lại.
"""

from pathlib import Path

import pandas as pd
import pytest

from scripts import build_catalog_sources as builder
from scripts import import_catalog

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "data" / "catalog"
# Trạm Đợt 2–3 đủ điều kiện ACTIVE (ready_for_db) sau lượt tra 11/12/2026; người dùng đồng ý kích hoạt sau N07.
READY_DOT23 = {4, 7, 10, 16, 17, 18, 19, 23, 24, 25}


def _csv(name):
    return pd.read_csv(CATALOG / name, dtype=str, keep_default_na=False)


@pytest.fixture(scope="module")
def lookup():
    return builder.load_lookup_csv(builder.DOT23_LOOKUP_CSV)


@pytest.fixture(scope="module")
def survey():
    return _csv("survey_raw_stations.csv"), _csv("survey_raw_ports.csv")


def _write_lookup(tmp_path, rows):
    columns = ["station_id", *builder.LOOKUP_STATION_FIELDS, *builder.LOOKUP_GROUP_FIELDS]
    base = {column: "" for column in columns}
    base.update({"station_id": "1", "trang_nguon": "https://example.test/1", "site": "example.test",
                 "loai_trang": "CHI_TIET", "doc_duoc": "CO", "tim_thay": "CO", "mo_24h": "CO",
                 "muc_do_tin_cay": "NIEM_YET"})
    path = tmp_path / "tra_cuu.csv"
    pd.DataFrame([{**base, **row} for row in rows], columns=columns).to_csv(path, index=False)
    return path


def test_lookup_covers_every_dot2_dot3_station_once(lookup, survey):
    stations, _ = survey
    dot23 = {int(sid) for sid in stations.loc[stations["dot"].isin(["2", "3"]), "station_id"]}
    assert len(dot23) == 76
    assert set(lookup) == dot23
    assert not set(lookup) & set(builder.DOT1_LOOKUP)


def test_lookup_rejects_station_rows_that_disagree(tmp_path):
    path = _write_lookup(tmp_path, [
        {"loai_dau": "CCS2", "dong_dien": "DC", "cong_suat_kw": "60", "so_luong": "2"},
        {"mo_24h": "KHONG_RO", "loai_dau": "Type2", "dong_dien": "AC", "cong_suat_kw": "7", "so_luong": "1"},
    ])
    with pytest.raises(builder.SurveyLookupError):
        builder.load_lookup_csv(path)


def test_lookup_rejects_data_from_unreadable_page_and_fractional_counts(tmp_path):
    unreadable = _write_lookup(tmp_path, [{"doc_duoc": "KHONG", "muc_do_tin_cay": "KHONG_RO"}])
    with pytest.raises(builder.SurveyLookupError):
        builder.load_lookup_csv(unreadable)
    fractional = _write_lookup(tmp_path, [{"loai_dau": "CCS2", "cong_suat_kw": "60", "so_luong": "1.5"}])
    with pytest.raises(builder.SurveyLookupError):
        builder.load_lookup_csv(fractional)


def test_committed_survey_raw_matches_lookup_without_guessing(lookup, survey):
    stations, ports = survey
    by_id = stations.set_index("station_id")
    for sid, entry in lookup.items():
        info, row = entry["station"], by_id.loc[str(sid)]
        assert row["link_chi_tiet"] == info["trang_nguon"]
        assert row["ngay_kiem_tra"] == builder.DOT23_LOOKUP_DATE
        assert row["bang_chung"] == info["trang_nguon"]
        for column in ("trang_thai_thuc_te", "mo_24h", "muc_do_tin_cay", "ma_tram_nguon", "loai_xe_phuc_vu"):
            assert row[column] == info[column], (sid, column)
        if info["lat"] != "":
            assert float(row["lat_xac_nhan"]) == pytest.approx(info["lat"])
            assert float(row["lng_xac_nhan"]) == pytest.approx(info["lng"])
        else:
            assert row["lat_xac_nhan"] == ""
        # Không nguồn nào ghi số xe sạc cùng lúc hay công suất toàn trạm.
        assert row["so_o_to_sac_cung_luc_toi_da"] == "" and row["cong_suat_toan_tram_kw"] == ""
        rows = ports[ports["station_id"] == str(sid)]
        assert len(rows) == len(entry["groups"]), sid
        for (_, port), group in zip(rows.iterrows(), entry["groups"]):
            assert port["so_xe_sac_cung_luc"] == ""
            assert port["so_luong"] == ("" if group["so_luong"] == "" else str(group["so_luong"]))
            assert port["loai_dau"] == group["loai_dau"] and port["danh_cho"] == group["danh_cho"]


def test_ready_stations_have_status_coordinates_and_car_ports(survey):
    stations, ports = survey
    dot23 = stations[stations["dot"].isin(["2", "3"])]
    ready = {int(sid) for sid in dot23.loc[dot23["ready_for_db"] == "True", "station_id"]}
    assert ready == READY_DOT23
    for sid in ready:
        row = dot23[dot23["station_id"] == str(sid)].iloc[0]
        assert row["trang_thai_thuc_te"] == "DANG_HOAT_DONG" and row["lat_xac_nhan"] != ""
        assert (ports.loc[ports["station_id"] == str(sid), "danh_cho"] == "O_TO").any()


def test_ready_dot2_dot3_stations_are_activated_and_the_rest_stay_pending(monkeypatch, tmp_path, lookup):
    assert set(builder.DOT23_ACTIVATE) == READY_DOT23
    monkeypatch.setattr(import_catalog, "DATA_DIR", str(tmp_path))
    _, stations, ports, _ = import_catalog.clean_and_extract_catalogs()
    dot23 = stations[stations["station_id"].isin(set(lookup))]
    activated = dot23[dot23["station_id"].isin(READY_DOT23)]
    assert len(activated) == 10 and (activated["status"] == "ACTIVE").all() and activated["verified"].all()
    assert (dot23.loc[~dot23["station_id"].isin(READY_DOT23), "status"] == "PENDING").all()
    pending_ports = ports["station_id"].isin(set(lookup) - READY_DOT23)
    assert not pending_ports.any()
    active = set(stations.loc[stations["status"] == "ACTIVE", "station_id"])
    assert active == set(builder.DOT1_LOOKUP) | READY_DOT23 | {901, 902, 903, 904}
    for name in ("port_cleaned.csv", "charging_station_cleaned.csv"):
        fresh = pd.read_csv(tmp_path / name, dtype=str, keep_default_na=False)
        committed = pd.read_csv(ROOT / "data" / name, dtype=str, keep_default_na=False)
        pd.testing.assert_frame_equal(fresh, committed, obj=name)


def test_activated_ports_follow_listed_counts(survey):
    _, survey_ports = survey
    demo = _csv("demo_seed_ports.csv")
    for sid in READY_DOT23:
        listed = survey_ports[survey_ports["station_id"] == str(sid)]
        configured = demo[demo["station_id"] == str(sid)]
        counted = pd.to_numeric(listed["so_luong"], errors="coerce")
        # Cổng có số niêm yết giữ đúng số; nhóm chỉ có kW (evmap) thành 1 cổng CCS2 giả định.
        expected = int(counted.fillna(1).sum())
        assert int(configured["so_cong"].astype(int).sum()) == expected, sid
        sockets = listed["loai_dau_nguon"] == builder.SOCKET
        assert int(configured.loc[configured["connector_type"] == "AC_HOME", "so_cong"].astype(int).sum()) == int(
            counted[sockets].sum())


def test_demo_count_reason_states_two_cars_per_post_one_per_listed_port(survey):
    _, survey_ports = survey
    demo = _csv("demo_seed_ports.csv")
    counted = demo[demo["ly_do_gia_dinh"] == builder.REASON_COUNT]
    assert not counted.empty
    assert set(counted["station_id"].astype(int)) <= set(builder.DEMO_PORT_IDS)
    assert "2 xe cùng lúc" in builder.REASON_COUNT and "1 cổng niêm yết = 1 xe" in builder.REASON_COUNT
    for _, port in counted.iterrows():
        source = survey_ports[(survey_ports["station_id"] == port["station_id"])
                              & (survey_ports["loai_dau"] == port["connector_type"])
                              & (pd.to_numeric(survey_ports["cong_suat_kw"], errors="coerce")
                                 == float(port["max_power_kw"]))]
        assert len(source) == 1
        # Số cổng giữ đúng số "cổng sạc" niêm yết (không nhân, không chia theo trụ).
        assert int(port["so_cong"]) == int(source.iloc[0]["so_luong"])
    assert (survey_ports["so_xe_sac_cung_luc"] == "").all()
