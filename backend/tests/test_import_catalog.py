import json

import pandas as pd
import pytest

from scripts import import_catalog


@pytest.fixture(autouse=True)
def _skip_demo_seed(monkeypatch):
    """Cursor giả chỉ trả lời truy vấn của seed khảo sát; DEMO_SEED được kiểm trên DB thật
    (backend/tests/test_seed_constraints.py)."""
    monkeypatch.setattr(import_catalog, "seed_demo_catalog", lambda *_args, **_kwargs: None)


@pytest.fixture(autouse=True)
def _record_execute_values(monkeypatch):
    """execute_values cần cursor psycopg2 thật; cursor giả chỉ ghi lại câu lệnh và các dòng."""
    def record(cursor, sql, rows, **_kwargs):
        cursor.statements.append((" ".join(sql.split()), list(rows)))
    monkeypatch.setattr(import_catalog, "execute_values", record)


class FakeCursor:
    def __init__(self, fail_on=None):
        self.statements = []
        self.fail_on = fail_on
        self.closed = False

    def executemany(self, query, values):
        self.statements.append((" ".join(query.split()), values))

    def execute(self, query, params=None):
        normalized = " ".join(query.split())
        self.statements.append((normalized, params))
        if self.fail_on and self.fail_on in normalized:
            raise RuntimeError("forced catalog insert failure")

    def fetchone(self):
        email, = self.statements[-1][1]
        known = {"admin@sharegrid.vn": (1, "ADMIN"), "user1@sharegrid.vn": (3, "USER")}
        return known.get(email, (2 + sum(map(ord, email)) % 100, "HOST"))

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self.fake_cursor = cursor
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return self.fake_cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def _empty_catalog_frames():
    model = pd.DataFrame([{
        "model_id": 2,
        "brand": "VinFast",
        "model_name": "VF 5 Plus",
        "vehicle_type": "CAR",
        "connector_type": "CCS2",
        "source_type": "REAL",
        "source_ref": "test",
        "battery_kwh": 37.23,
        "max_kw": 50.0,
        "max_ac_kw": 6.6,
        "max_dc_kw": 50.0,
        "standard_charger_kw": None,
        "data_note": "test fixture",
    }])
    return model, pd.DataFrame(), pd.DataFrame(), pd.DataFrame()


def test_demo_vehicle_is_inserted_after_its_model(monkeypatch):
    cursor = FakeCursor()
    connection = FakeConnection(cursor)
    monkeypatch.setattr(import_catalog.psycopg2, "connect", lambda **_kwargs: connection)

    import_catalog.seed_postgres_database(*_empty_catalog_frames())

    statements = [sql for sql, _params in cursor.statements]
    model_index = next(i for i, sql in enumerate(statements) if "INSERT INTO vehicle_model" in sql)
    demo_vehicle_index = next(i for i, sql in enumerate(statements) if "INSERT INTO vehicle (" in sql)
    assert model_index < demo_vehicle_index
    assert connection.commits == 1
    assert connection.rollbacks == 0


def test_upsert_loads_reference_coordinates_without_verifying_station(monkeypatch, tmp_path):
    monkeypatch.setattr(import_catalog, "DATA_DIR", str(tmp_path))
    models, stations, _, _ = import_catalog.clean_and_extract_catalogs()
    station = stations.loc[stations["station_id"] == 1]
    row = station.iloc[0]
    assert row["status"] == "PENDING"
    assert not row["verified"]
    lat, lng = row["lat"], row["lng"]
    assert pd.notna(lat) and pd.notna(lng)

    cursor = FakeCursor()
    connection = FakeConnection(cursor)
    monkeypatch.setattr(import_catalog.psycopg2, "connect", lambda **_kwargs: connection)
    import_catalog.seed_postgres_database(models, station, pd.DataFrame(), pd.DataFrame())

    sql, params = next(
        (sql, params) for sql, params in cursor.statements if sql.startswith("INSERT INTO charging_station")
    )
    values, conflict = sql.split("ON CONFLICT (station_id) DO UPDATE SET", 1)
    assert "ST_SetSRID(ST_MakePoint(%s, %s), 4326)" in values
    assert params[14:18] == (lat, lng, lng, lat)
    for column in ("lat", "lng", "location"):
        assert f"{column} = EXCLUDED.{column}" in conflict
    assert connection.commits == 1


def test_catalog_insert_failure_rolls_back_prints_real_error_and_exits(monkeypatch, capsys):
    cursor = FakeCursor(fail_on="INSERT INTO vehicle_model")
    connection = FakeConnection(cursor)
    monkeypatch.setattr(import_catalog.psycopg2, "connect", lambda **_kwargs: connection)

    with pytest.raises(SystemExit) as raised:
        import_catalog.seed_postgres_database(*_empty_catalog_frames())

    assert raised.value.code == 1
    assert "forced catalog insert failure" in capsys.readouterr().err
    assert connection.commits == 0
    assert connection.rollbacks == 1
    assert connection.closed and cursor.closed

def test_seed_preserves_existing_role_and_skips_incompatible_vehicle(monkeypatch):
    cursor = FakeCursor()
    fetchone = cursor.fetchone

    def existing_user():
        uid, role = fetchone()
        return (uid, "HOST") if role == "USER" else (uid, role)

    monkeypatch.setattr(cursor, "fetchone", existing_user)
    connection = FakeConnection(cursor)
    monkeypatch.setattr(import_catalog.psycopg2, "connect", lambda **_: connection)
    import_catalog.seed_postgres_database(*_empty_catalog_frames())
    account_writes = [sql for sql, _ in cursor.statements if sql.startswith("INSERT INTO app_user")]
    assert len(account_writes) == 3 + 3  # ADMIN, host1, USER + host2..host4 của DEMO_SEED
    assert all("ON CONFLICT (email) DO NOTHING" in sql for sql in account_writes)
    assert not any("INSERT INTO vehicle (" in sql for sql, _ in cursor.statements)
    assert connection.commits == 1


# ---------------------------------------------------------------------------
# EV-A02: SURVEY_RAW + DEMO_SEED, một cổng = một xe sạc cùng lúc.

def _survey_station(station_id=7, **overrides):
    row = {
        "station_id": str(station_id), "ten": f"Trạm thử {station_id}", "dia_chi": "Hải Châu, Đà Nẵng",
        "province": "Đà Nẵng", "trang_thai_thuc_te": "DANG_HOAT_DONG", "mo_24h": "CO", "gio_mo": "",
        "gio_dong": "", "gio_toa_nha_hoac_bai_xe": "", "cong_suat_toan_tram_kw": float("nan"),
        "lat_xac_nhan": 16.05, "lng_xac_nhan": 108.2, "lat_tham_khao": float("nan"),
        "lng_tham_khao": float("nan"), "muc_do_tin_cay": "TAI_CHO", "kw_cong_lon_nhat_cu": 60.0,
        "so_cong_niem_yet_cu": 4.0, "source_type": "SURVEY", "link_chi_tiet": "https://example.test/tram",
        "source_ref": "", "listed_network": "", "area_label": "",
    }
    row.update(overrides)
    return row


def _survey_port(station_id=7, **overrides):
    row = {"station_id": str(station_id), "loai_dau": "CCS2", "cong_suat_kw": 60.0, "so_luong": 4.0,
           "so_xe_sac_cung_luc": 2.0, "danh_cho": "O_TO", "muc_do_tin_cay": "TAI_CHO"}
    row.update(overrides)
    return row


def _build(stations, ports, demo_ports=(), overrides=()):
    empty_demo = pd.DataFrame(columns=["station_id"])
    return import_catalog.build_station_catalog(
        pd.DataFrame(stations), pd.DataFrame(ports), empty_demo,
        pd.DataFrame(list(overrides), columns=["station_id", "owner_email", "admin_duyet_demo"]),
        pd.DataFrame(list(demo_ports), columns=["station_id", "connector_type", "control_type",
                                                "min_power_kw", "max_power_kw", "so_cong"]))


def test_two_posts_two_heads_but_two_cars_become_two_ports():
    stations, ports = _build([_survey_station()], [_survey_port(so_luong=4.0, so_xe_sac_cung_luc=2.0)])
    assert len(ports) == 2
    assert set(ports["source_type"]) == {"SURVEY"}
    assert list(ports["port_code"]) == ["P1", "P2"]
    station = stations.iloc[0]
    assert station["status"] == "ACTIVE" and station["verified"]


def test_station_without_simultaneous_count_uses_simulated_demo_config():
    demo = {"station_id": "7", "connector_type": "CCS2", "control_type": "CONTINUOUS",
            "min_power_kw": 2.0, "max_power_kw": 120.0, "so_cong": 3}
    stations, ports = _build([_survey_station(muc_do_tin_cay="NIEM_YET")],
                             [_survey_port(so_xe_sac_cung_luc=float("nan"), muc_do_tin_cay="NIEM_YET")],
                             demo_ports=[demo])
    assert len(ports) == 3 and set(ports["source_type"]) == {"SIMULATED"}
    station = stations.iloc[0]
    assert json.loads(station["field_sources"])["ports"] == "SIMULATED"
    # NIEM_YET không đủ để verified nếu ADMIN chưa duyệt demo.
    assert station["status"] == "ACTIVE" and not station["verified"]


def test_admin_demo_approval_marks_verified_with_simulated_label():
    demo = {"station_id": "7", "connector_type": "CCS2", "control_type": "CONTINUOUS",
            "min_power_kw": 2.0, "max_power_kw": 60.0, "so_cong": 1}
    approval = {"station_id": "7", "owner_email": "host2@sharegrid.vn", "admin_duyet_demo": "True"}
    stations, _ = _build([_survey_station(muc_do_tin_cay="NIEM_YET")],
                         [_survey_port(so_xe_sac_cung_luc=float("nan"))], demo_ports=[demo], overrides=[approval])
    station = stations.iloc[0]
    assert station["verified"] and station["owner_email"] == "host2@sharegrid.vn"
    assert json.loads(station["field_sources"])["verified"] == "SIMULATED"


def test_office_hours_station_is_not_24h():
    stations, _ = _build([_survey_station(mo_24h="KHONG", gio_mo="06:00", gio_dong="22:00")], [_survey_port()])
    station = stations.iloc[0]
    assert (station["open_time"], station["close_time"], bool(station["is_24h"])) == ("06:00", "22:00", False)
    assert json.loads(station["field_sources"])["open_hours"] == "TAI_CHO"


def test_opening_hours_intersect_building_hours_and_unknown_is_assumed_24h():
    stations, _ = _build([
        _survey_station(1, mo_24h="KHONG", gio_mo="06:00", gio_dong="23:00",
                        gio_toa_nha_hoac_bai_xe="TTTM 09:30–22:00"),
        _survey_station(2, mo_24h="KHONG_RO"),
    ], [_survey_port(1), _survey_port(2)])
    mall, unknown = stations.iloc[0], stations.iloc[1]
    assert (mall["open_time"], mall["close_time"], bool(mall["is_24h"])) == ("09:30", "22:00", False)
    assert bool(unknown["is_24h"]) and json.loads(unknown["field_sources"])["open_hours"] == "ASSUMED"


def test_missing_station_power_is_sum_of_port_kw_labelled_assumed():
    stations, _ = _build([_survey_station()], [
        _survey_port(cong_suat_kw=120.0, so_luong=2.0, so_xe_sac_cung_luc=2.0),
        _survey_port(loai_dau="Type2", cong_suat_kw=7.0, so_luong=1.0, so_xe_sac_cung_luc=1.0),
    ])
    station = stations.iloc[0]
    assert station["station_power_kw"] == pytest.approx(247.0)  # không phải 250 kW suy từ cổng 120 kW
    assert json.loads(station["field_sources"])["station_power_kw"] == "ASSUMED"


def test_station_power_uses_survey_value_when_present():
    stations, _ = _build([_survey_station(cong_suat_toan_tram_kw=90.0)], [_survey_port()])
    assert stations.iloc[0]["station_power_kw"] == 90.0
    assert json.loads(stations.iloc[0]["field_sources"])["station_power_kw"] == "TAI_CHO"


def test_simultaneous_count_above_listed_heads_is_rejected():
    with pytest.raises(import_catalog.CatalogDataError, match="so_xe_sac_cung_luc"):
        _build([_survey_station()], [_survey_port(so_luong=1.0, so_xe_sac_cung_luc=2.0)])


def test_station_without_ports_stays_pending_without_power_guess():
    stations, ports = _build([_survey_station()], [])
    assert ports.empty
    station = stations.iloc[0]
    assert station["status"] == "PENDING" and not station["verified"]
    assert station["station_power_kw"] == 0


def test_date_cell_in_numeric_column_is_reported_not_imported(monkeypatch, tmp_path):
    import datetime

    frame = pd.DataFrame({"battery_kwh": [37.23, datetime.datetime(2026, 2, 7)], "max_kw": [50.0, 6.6]},
                         dtype=object)
    with pytest.raises(import_catalog.CatalogDataError, match="dòng 3, cột battery_kwh"):
        import_catalog.ensure_no_date_cells(frame, ["battery_kwh", "max_kw"], "task1.xlsx")

    csv_dir = tmp_path / "catalog"
    csv_dir.mkdir()
    (csv_dir / "survey_raw_ports.csv").write_text("station_id,cong_suat_kw\n2,2026-06-06\n", encoding="utf-8")
    monkeypatch.setattr(import_catalog, "CATALOG_DIR", str(csv_dir))
    with pytest.raises(import_catalog.CatalogDataError, match="cong_suat_kw"):
        import_catalog._read_catalog_csv("survey_raw_ports.csv", ("cong_suat_kw",))


def test_xlsx_reader_keeps_date_cells_for_validation(tmp_path):
    import datetime

    import openpyxl

    path = tmp_path / "task1.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "vehicle_model"
    sheet.append(["model_name", "battery_kwh"])
    sheet.append(["VF 3", datetime.datetime(2026, 5, 3)])
    workbook.save(path)
    frame = import_catalog.read_xlsx_sheet(str(path), "vehicle_model")
    with pytest.raises(import_catalog.CatalogDataError):
        import_catalog.ensure_no_date_cells(frame, ["battery_kwh"], "task1.xlsx")


def test_committed_catalog_keeps_bookable_car_and_motorbike_stations_in_clusters_1_and_2(monkeypatch, tmp_path):
    monkeypatch.setattr(import_catalog, "DATA_DIR", str(tmp_path))
    _, stations, ports, tariffs = import_catalog.clean_and_extract_catalogs()
    bookable = stations[(stations["status"] == "ACTIVE") & stations["verified"].astype(bool)]
    active_ports = ports[ports["status"] == "ACTIVE"].merge(bookable[["station_id", "cluster_id"]], on="station_id")
    for cluster in (1, 2):
        connectors = set(active_ports.loc[active_ports["cluster_id"] == cluster, "connector_type"])
        assert {"CCS2", "AC_HOME"} <= connectors
    # Không còn trần 6 DC + 1 AC: trạm 2 có 30 cổng ô tô + 31 ổ cắm niêm yết.
    assert (ports["station_id"] == 2).sum() == 61
    assert (~stations["is_24h"].astype(bool)).sum() >= 3
    assert stations["owner_email"].nunique() >= 3
    demo = stations[stations["data_layer"] == "DEMO_SEED"]
    assert (demo["source_type"] == "SIMULATED").all() and not demo.empty
    survey_active = stations[(stations["data_layer"] == "SURVEY_RAW") & (stations["status"] == "ACTIVE")]
    for _, station in survey_active.iterrows():
        port_kw = ports.loc[ports["station_id"] == station["station_id"], "max_power_kw"].sum()
        assert station["station_power_kw"] == pytest.approx(port_kw)
    assert (tariffs["source_ref"].str.len() <= 100).all()


def test_seed_writes_field_sources_and_labels_db_only_demo_stations(monkeypatch, tmp_path):
    monkeypatch.setattr(import_catalog, "DATA_DIR", str(tmp_path))
    models, stations, ports, _ = import_catalog.clean_and_extract_catalogs()
    stations, ports = stations[stations["station_id"] == 2], ports[ports["station_id"] == 2]
    cursor = FakeCursor()
    monkeypatch.setattr(import_catalog.psycopg2, "connect", lambda **_kwargs: FakeConnection(cursor))
    import_catalog.seed_postgres_database(models, stations, ports, pd.DataFrame())

    station_rows = next(rows for sql, rows in cursor.statements if sql.startswith("UPDATE charging_station AS s"))
    port_rows = next(rows for sql, rows in cursor.statements if sql.startswith("UPDATE port AS p SET source_type = v"))
    assert json.loads(station_rows[0][1])["ports"] == "SIMULATED"
    assert len(port_rows) == 61 and {row[2] for row in port_rows} == {"SIMULATED"}
    demo_updates = [sql for sql, _ in cursor.statements if "WHERE source_type = 'SIMULATED'" in sql
                    or "s.source_type = 'SIMULATED'" in sql]
    assert len(demo_updates) == 2
