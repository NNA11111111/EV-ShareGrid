# scripts/import_catalog.py
"""
Làm sạch & nạp catalog (G2: TASK-12, viết lại theo EV-A02 ngày 11/12/2026).

Nguồn:
 - docs/dataofanh/task1.xlsx: 19 mẫu xe điện thực tế.
 - data/catalog/survey_raw_*.csv (SURVEY_RAW): 107 trạm khảo sát + cổng niêm yết, không suy đoán.
 - data/catalog/demo_seed_*.csv (DEMO_SEED): HOST demo, bãi demo, cấu hình cổng giả định; mọi dòng SIMULATED.
 Hai bảng nguồn dựng bằng `scripts/build_catalog_sources.py`.

Quy tắc chính:
 - Một cổng (`port`) = một chỗ sạc được MỘT xe cùng lúc. Cổng khảo sát lấy từ `so_xe_sac_cung_luc`,
   không từ số đầu dây hay `listed_port_count`. Thiếu số này thì dùng cấu hình DEMO_SEED (nhãn SIMULATED).
 - `station_power_kw`: dùng `cong_suat_toan_tram_kw` khi có; không có thì = tổng kW các cổng, nhãn ASSUMED.
   Không bao giờ suy từ kW của một cổng.
 - Giờ mở cửa: giao của giờ trạm và giờ tòa nhà; `KHONG_RO`/trống thì 24h, nhãn ASSUMED.
 - ACTIVE khi `trang_thai_thuc_te = DANG_HOAT_DONG`, có tọa độ, có ≥ 1 dòng cổng ô tô và có cổng trong hệ thống.
   `verified = TRUE` khi nguồn là TAI_CHO/NHA_VAN_HANH, hoặc khi DEMO_SEED ghi "ADMIN duyệt cho demo".
 - Ô kiểu ngày trong cột số (lỗi 7.2 → 07/02) dừng import với thông báo lỗi, không nhập im lặng.
Tác giả gốc: Thắng (thangchien1607@gmail.com)
"""

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
from contextlib import closing

import pandas as pd
import psycopg2
from psycopg2.extras import execute_values

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from backend.migrations import sync_id_sequences  # noqa: E402
from scripts.demo_seed import DEMO_HOSTS, seed_demo_catalog  # noqa: E402

# Bảng nạp ID tường minh -> cột khóa; sequence phải được đẩy lên sau seed.
SEEDED_ID_KEYS = {
    "app_user": "user_id",
    "grid_cluster": "cluster_id",
    "vehicle_model": "model_id",
    "vehicle": "vehicle_id",
    "charging_station": "station_id",
    "port": "port_id",
    "tariff_window": "tariff_id",
}

DB_CONFIG = {
    "dbname": os.environ.get("POSTGRES_DB", "ev_sharegrid"),
    "user": os.environ.get("POSTGRES_USER", "postgres"),
    "password": os.environ.get("POSTGRES_PASSWORD"),
    "host": os.environ.get("POSTGRES_HOST", "localhost"),
    "port": int(os.environ.get("POSTGRES_PORT", 5432))
}

BASE_DIR = ROOT_DIR
DATA_DIR = os.path.join(BASE_DIR, "data")
CATALOG_DIR = os.path.join(DATA_DIR, "catalog")
DOCS_DIR = os.path.join(BASE_DIR, "docs")
DATAOFANH_DIR = os.path.join(DOCS_DIR, "dataofanh")
CONNECTOR_ALIASES = {
    "CCS2_DC": "CCS2",
    "AC_HOME_VINFAST_ADAPTER": "AC_HOME",
}
CONNECTOR_TYPES = {"CCS2", "Type2", "CHAdeMO", "AC_HOME"}
SURVEY_CONNECTORS = {"CCS2": "CCS2", "Type2": "Type2", "CHAdeMO": "CHAdeMO", "O_CAM_XE_MAY": "AC_HOME"}
CONFIRMED_SOURCES = {"TAI_CHO", "NHA_VAN_HANH"}
# Đối chiếu EV-A01 (docs/EV_A01_xac_minh.md): khung giờ đã đọc bản gốc QĐ 963; đơn giá QĐ 2892
# mới có nguồn báo chí nên chưa gắn REAL. Cột tariff_window.source_ref tối đa 100 ký tự.
TARIFF_SOURCE_REF = "Giờ: QĐ 963/QĐ-BCT Đ1 (bản gốc); giá: QĐ 2892/QĐ-BCT PL 3.2.2 (báo chí, chưa đối chiếu PL)"
TARIFF_VALID_FROM = "2026-11-01"
DEMO_TARIFF_WINDOWS = (
    ("MON_SAT", "OFF_PEAK", "00:00", "06:00", 1620),
    ("MON_SAT", "NORMAL", "06:00", "17:30", 2700),
    ("MON_SAT", "PEAK", "17:30", "22:30", 4212),
    ("MON_SAT", "NORMAL", "22:30", "24:00", 2700),
    ("SUNDAY", "OFF_PEAK", "00:00", "06:00", 1620),
    ("SUNDAY", "NORMAL", "06:00", "24:00", 2700),
)
BASE_USERS = (
    ('ADMIN', 'Quản trị Hệ thống ShareGrid', 'admin@sharegrid.vn', '0901000001', 100.00),
    ('HOST', 'Nguyễn Văn Chủ Trạm (Đà Nẵng)', 'host1@sharegrid.vn', '0901000002', 98.50),
    ('USER', 'Trần Thị Khách Hàng', 'user1@sharegrid.vn', '0901000003', 95.00),
)
DEFAULT_OWNER = "host1@sharegrid.vn"
SIMULATED_FIELDS = ("coordinates", "open_hours", "owner", "ports", "service_fee_vnd", "station_power_kw",
                    "status", "verified")
PORT_ID_BASE = 100000  # Tránh trùng port_id 1001–1418 của catalog cũ khi nạp lại DB cũ.
VEHICLE_NUMERIC = ("battery_kwh", "max_kw", "max_ac_kw", "max_dc_kw", "standard_charger_kw")
STATION_NUMERIC = ("so_o_to_sac_cung_luc_toi_da", "cong_suat_toan_tram_kw", "gia_sac_vnd_kwh",
                   "lat_xac_nhan", "lng_xac_nhan", "lat_tham_khao", "lng_tham_khao")
PORT_NUMERIC = ("cong_suat_kw", "so_luong", "so_xe_sac_cung_luc")
DEMO_PORT_NUMERIC = ("min_power_kw", "max_power_kw", "so_cong")
DATE_TEXT = re.compile(
    r"^\s*(\d{4}-\d{1,2}-\d{1,2}([ T]\d{1,2}:\d{2}(:\d{2})?)?|\d{1,2}/\d{1,2}/\d{2,4})\s*$"
)
TIME_TEXT = re.compile(r"(\d{1,2})[:h](\d{2})")


class CatalogDataError(ValueError):
    """Dữ liệu nguồn sai định dạng; import dừng thay vì nhập im lặng."""


def _configure_console_encoding():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def _blank(value):
    return value is None or (isinstance(value, float) and math.isnan(value)) or (
        isinstance(value, str) and not value.strip())


def ensure_no_date_cells(frame, columns, source):
    """Báo lỗi khi cột số chứa ô kiểu ngày (Excel đổi 7.2 thành 07/02) thay vì nhập sai."""
    errors = []
    for column in columns:
        if column not in frame:
            continue
        for index, value in frame[column].items():
            is_date = isinstance(value, (dt.date, dt.datetime, pd.Timestamp))
            if is_date or (isinstance(value, str) and DATE_TEXT.match(value)):
                errors.append(f"dòng {index + 2}, cột {column}: {value!r}")
    if errors:
        raise CatalogDataError(
            f"{source}: ô kiểu ngày trong cột số (lỗi 'số thành ngày', ví dụ 7.2 → 07/02). "
            f"Sửa ô về số rồi chạy lại: " + "; ".join(errors[:10])
        )


def read_xlsx_sheet(path, sheet):
    """Đọc sheet giữ nguyên kiểu ô (ô ngày vẫn là datetime để kiểm tra được)."""
    import openpyxl

    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    rows = workbook[sheet].iter_rows(values_only=True)
    header = list(next(rows))
    keep = [i for i, name in enumerate(header) if name is not None]
    data = [[row[i] for i in keep] for row in rows if any(cell is not None for cell in row)]
    workbook.close()
    return pd.DataFrame(data, columns=[header[i] for i in keep], dtype=object)


def _read_catalog_csv(name, numeric=()):
    frame = pd.read_csv(os.path.join(CATALOG_DIR, name), dtype=str, keep_default_na=False)
    ensure_no_date_cells(frame, numeric, f"data/catalog/{name}")
    for column in numeric:
        if column in frame:
            try:
                frame[column] = pd.to_numeric(frame[column].replace("", None))
            except (ValueError, TypeError) as exc:
                raise CatalogDataError(f"data/catalog/{name}: cột {column} có giá trị không phải số ({exc}).") from exc
    return frame


def normalize_connector_type(value):
    source_value = "CCS2" if pd.isna(value) else str(value).strip()
    connector_type = CONNECTOR_ALIASES.get(source_value, source_value)
    if connector_type not in CONNECTOR_TYPES:
        raise ValueError(f"Chuẩn đầu nối không được hỗ trợ: {source_value!r}")
    return connector_type, source_value if source_value != connector_type else None


def _number(value, default=None):
    return default if _blank(value) else float(value)


def clean_vehicle_models():
    task1_path = os.path.join(DATAOFANH_DIR, "task1.xlsx")
    frame = read_xlsx_sheet(task1_path, "vehicle_model")
    ensure_no_date_cells(frame, VEHICLE_NUMERIC, "docs/dataofanh/task1.xlsx")
    cleaned_models = []
    for idx, m in enumerate(frame.to_dict("records"), start=1):
        connector, source_connector = normalize_connector_type(m.get("connector_type"))
        raw_note = m.get("data_note")
        data_note = "" if _blank(raw_note) else str(raw_note).strip()
        if source_connector:
            alias_note = f"Chuẩn đầu nối nguồn {source_connector} được chuẩn hóa thành {connector}."
            data_note = " ".join(part for part in (data_note, alias_note) if part)
        cleaned_models.append({
            "model_id": idx,
            "brand": m.get("brand") or "VinFast",
            "model_name": m.get("model_name") or "Unknown",
            "vehicle_type": m.get("vehicle_type") or "CAR",
            "connector_type": connector,
            "source_type": m.get("source_type") or "REAL",
            "source_ref": m.get("source_ref") or "",
            "battery_kwh": _number(m.get("battery_kwh"), 40.0),
            "max_kw": _number(m.get("max_kw"), 60.0),
            "max_ac_kw": _number(m.get("max_ac_kw")),
            "max_dc_kw": _number(m.get("max_dc_kw")),
            "standard_charger_kw": _number(m.get("standard_charger_kw")),
            "data_note": data_note,
        })
    return pd.DataFrame(cleaned_models)


def assign_cluster(province, address):
    """Cụm điều phối theo tỉnh/địa chỉ (cấu hình dự án, không phải dữ liệu EVN)."""
    if province == "Hà Nội":
        return 3
    if province in ("TP. Hồ Chí Minh", "TP.HCM"):
        return 4
    if province == "Đà Nẵng" and any(k in address for k in ("Sơn Trà", "Ngũ Hành Sơn", "Hòa Hải", "Hòa Quý")):
        return 2
    return 1


def parse_time(value):
    if _blank(value):
        return None
    match = TIME_TEXT.search(str(value))
    if not match:
        raise CatalogDataError(f"Giờ không đúng dạng HH:MM: {value!r}")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour == 24 and minute == 0:
        return "23:59"
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise CatalogDataError(f"Giờ ngoài khoảng 00:00–23:59: {value!r}")
    return f"{hour:02d}:{minute:02d}"


def parse_hours_range(text):
    """Lấy khoảng giờ đầu tiên dạng 'HH:MM–HH:MM' trong một chuỗi mô tả (ví dụ 'TTTM 09:30–22:00')."""
    if _blank(text):
        return None
    found = TIME_TEXT.findall(str(text))
    if len(found) < 2:
        return None
    return parse_time(":".join(found[0])), parse_time(":".join(found[1]))


def resolve_open_hours(station):
    """Trả (open_time, close_time, is_24h, nhãn) theo quy tắc mục 3.5 kế hoạch EV-A02."""
    reliability = station.get("muc_do_tin_cay") or "KHONG_RO"
    flag = (station.get("mo_24h") or "").strip().upper()
    building = parse_hours_range(station.get("gio_toa_nha_hoac_bai_xe"))
    if flag == "CO":
        hours, label = None, reliability
    elif flag == "KHONG":
        opening, closing_time = parse_time(station.get("gio_mo")), parse_time(station.get("gio_dong"))
        if not (opening and closing_time):
            raise CatalogDataError(f"Trạm {station.get('station_id')}: mo_24h=KHONG nhưng thiếu gio_mo/gio_dong.")
        hours, label = (opening, closing_time), reliability
    else:
        return "00:00", "23:59", True, "ASSUMED"
    if building:
        if hours is None:
            hours = building
        elif hours[0] < hours[1] and building[0] < building[1]:
            hours = (max(hours[0], building[0]), min(hours[1], building[1]))
            if hours[0] >= hours[1]:
                raise CatalogDataError(f"Trạm {station.get('station_id')}: giờ trạm và giờ tòa nhà không giao nhau.")
    if hours is None:
        return "00:00", "23:59", True, label
    return hours[0], hours[1], False, label


def _survey_port_groups(rows):
    """Nhóm cổng từ Cong_sac đã tra: chỉ dòng có so_xe_sac_cung_luc và loại đầu hệ thống hỗ trợ."""
    groups = []
    for row in rows:
        simultaneous, listed = row.get("so_xe_sac_cung_luc"), row.get("so_luong")
        if _blank(simultaneous):
            continue
        simultaneous = int(simultaneous)
        if not _blank(listed) and simultaneous > int(listed):
            raise CatalogDataError(
                f"Trạm {row['station_id']}: so_xe_sac_cung_luc={simultaneous} > so_luong={int(listed)}.")
        connector = SURVEY_CONNECTORS.get(str(row.get("loai_dau")).strip())
        if connector is None or simultaneous <= 0:
            continue
        kw = float(row["cong_suat_kw"])
        on_off = connector == "AC_HOME"
        groups.append({
            "connector_type": connector, "control_type": "ON_OFF_SWITCH" if on_off else "CONTINUOUS",
            "min_power_kw": kw if on_off else (2.0 if connector in ("CCS2", "CHAdeMO") else 1.4),
            "max_power_kw": kw, "count": simultaneous, "source_type": "SURVEY",
        })
    return groups


def _demo_port_groups(rows):
    return [{
        "connector_type": row["connector_type"], "control_type": row["control_type"],
        "min_power_kw": float(row["min_power_kw"]), "max_power_kw": float(row["max_power_kw"]),
        "count": int(row["so_cong"]), "source_type": "SIMULATED",
    } for row in rows]


def _vehicle_type(groups, fallback):
    car = any(g["connector_type"] != "AC_HOME" for g in groups)
    bike = any(g["connector_type"] == "AC_HOME" for g in groups)
    if car and bike:
        return "ALL"
    if car:
        return "CAR"
    if bike:
        return "MOTORBIKE"
    return fallback if fallback in ("CAR", "MOTORBIKE") else "ALL"


def _expand_ports(station_id, groups, active):
    ports = []
    for group in groups:
        for _ in range(group["count"]):
            seq = len(ports) + 1
            ports.append({
                "port_id": PORT_ID_BASE + station_id * 1000 + seq,
                "station_id": station_id,
                "port_code": f"P{seq}",
                "connector_type": group["connector_type"],
                "control_type": group["control_type"],
                "status": "ACTIVE" if active else "MAINTENANCE",
                "min_power_kw": group["min_power_kw"],
                "max_power_kw": group["max_power_kw"],
                "source_type": group["source_type"],
            })
    if len(ports) > 999:
        raise CatalogDataError(f"Trạm {station_id} có hơn 999 cổng; cần đổi cách đánh port_id.")
    return ports


def _service_fee(listed_max_kw):
    return 10000.0 if (listed_max_kw and listed_max_kw >= 60) else 5000.0


def build_station_catalog(survey_stations, survey_ports, demo_stations, demo_overrides, demo_ports):
    """Gộp SURVEY_RAW + DEMO_SEED thành bảng trạm/cổng của hệ thống, kèm nhãn nguồn từng trường."""
    ports_by_station, demo_by_station = {}, {}
    for row in survey_ports.to_dict("records"):
        ports_by_station.setdefault(int(row["station_id"]), []).append(row)
    for row in demo_ports.to_dict("records"):
        demo_by_station.setdefault(int(row["station_id"]), []).append(row)
    overrides = {int(r["station_id"]): r for r in demo_overrides.to_dict("records")}

    stations, ports = [], []
    for st in survey_stations.to_dict("records"):
        sid = int(st["station_id"])
        survey_rows = ports_by_station.get(sid, [])
        groups = _survey_port_groups(survey_rows)
        ports_label = "SURVEY" if groups else None
        if not groups and sid in demo_by_station:
            groups, ports_label = _demo_port_groups(demo_by_station[sid]), "SIMULATED"
        lat = st["lat_xac_nhan"] if not _blank(st["lat_xac_nhan"]) else st["lat_tham_khao"]
        lng = st["lng_xac_nhan"] if not _blank(st["lng_xac_nhan"]) else st["lng_tham_khao"]
        has_coords = not (_blank(lat) or _blank(lng)) and math.isfinite(float(lat)) and math.isfinite(float(lng))
        has_car_row = any(r.get("danh_cho") == "O_TO" for r in survey_rows)
        reliability = st.get("muc_do_tin_cay") or "KHONG_RO"
        active = (st.get("trang_thai_thuc_te") == "DANG_HOAT_DONG" and has_coords and has_car_row and bool(groups))
        override = overrides.get(sid)
        demo_approved = bool(override) and str(override.get("admin_duyet_demo")).upper() == "TRUE"
        verified = active and (reliability in CONFIRMED_SOURCES or demo_approved)
        open_time, close_time, is_24h, hours_label = resolve_open_hours(st)
        station_ports = _expand_ports(sid, groups, active)
        if not _blank(st.get("cong_suat_toan_tram_kw")) and float(st["cong_suat_toan_tram_kw"]) > 0:
            station_power_kw, power_label = float(st["cong_suat_toan_tram_kw"]), reliability
            power_note = "station_power_kw theo cong_suat_toan_tram_kw khảo sát."
        else:
            station_power_kw = round(sum(p["max_power_kw"] for p in station_ports), 3)
            power_label = "ASSUMED"
            power_note = ("station_power_kw = tổng kW các cổng (trạm không có trần riêng, trần cụm vẫn giới hạn); "
                          "không suy từ kW một cổng.")
        listed_max = _number(st.get("kw_cong_lon_nhat_cu"))
        owner_email = (override or {}).get("owner_email") or DEFAULT_OWNER
        field_sources = {
            "status": reliability, "coordinates": "NIEM_YET" if has_coords else "KHONG_RO",
            "open_hours": hours_label, "ports": ports_label or "KHONG_RO", "station_power_kw": power_label,
            "service_fee_vnd": "ASSUMED", "owner": "SIMULATED",
            "verified": reliability if verified and not demo_approved else ("SIMULATED" if verified else reliability),
        }
        notes = [power_note,
                 "Cổng: " + {"SURVEY": "theo so_xe_sac_cung_luc khảo sát.",
                             "SIMULATED": "cấu hình DEMO_SEED (SIMULATED) vì chưa có số xe sạc cùng lúc.",
                             None: "chưa có dữ liệu cổng."}[ports_label],
                 "Giờ mở cửa: " + ("giả định 24h (nguồn không rõ)." if hours_label == "ASSUMED"
                                   else f"theo nguồn ({hours_label})."),
                 f"Chủ trạm: HOST demo {owner_email}.", "service_fee_vnd suy ra từ kw_cong_lon_nhat_cu (giả định)."]
        if demo_approved:
            notes.append("verified=TRUE nghĩa là ADMIN duyệt cho demo; nguồn khảo sát là " + reliability + ".")
        stations.append({
            "station_id": sid,
            "cluster_id": assign_cluster(st["province"], st["dia_chi"]),
            "owner_email": owner_email,
            "name": st["ten"][:100],
            "address": st["dia_chi"],
            "province": st["province"],
            "area_label": st.get("area_label") or "",
            "supported_vehicle_type": _vehicle_type(groups, ""),
            "status": "ACTIVE" if active else "PENDING",
            "ocpp_id": f"OCPP_VN_ST_{sid:04d}",
            "phone": "0905000115",
            "osm_id": "",
            "source_type": st.get("source_type") or "SURVEY",
            "source_ref": st.get("link_chi_tiet") or st.get("source_ref") or "",
            "lat": float(lat) if has_coords else None,
            "lng": float(lng) if has_coords else None,
            "open_time": open_time, "close_time": close_time, "is_24h": is_24h,
            "verified": verified,
            "station_power_kw": station_power_kw,
            "service_fee_vnd": _service_fee(listed_max),
            "price_override_vnd_kwh": None,
            "max_session_minutes": 360,
            "rating": None,
            "listed_network": st.get("listed_network") or "",
            "listed_port_count": None if _blank(st.get("so_cong_niem_yet_cu")) else int(float(st["so_cong_niem_yet_cu"])),
            "listed_max_port_kw": listed_max,
            "data_layer": "SURVEY_RAW",
            "field_sources": json.dumps(field_sources, ensure_ascii=False, sort_keys=True),
            "qa_notes": " ".join(notes),
        })
        ports.extend(station_ports)

    for st in demo_stations.to_dict("records"):
        sid = int(st["station_id"])
        groups = _demo_port_groups(demo_by_station.get(sid, []))
        station_ports = _expand_ports(sid, groups, True)
        is_24h = str(st["is_24h"]).upper() == "TRUE"
        stations.append({
            "station_id": sid, "cluster_id": int(st["cluster_id"]), "owner_email": st["owner_email"],
            "name": st["name"], "address": st["address"], "province": st["province"], "area_label": "DEMO",
            "supported_vehicle_type": _vehicle_type(groups, ""), "status": "ACTIVE",
            "ocpp_id": f"OCPP_DEMO_{sid:04d}", "phone": "0905000115", "osm_id": "",
            "source_type": "SIMULATED", "source_ref": "DEMO_SEED (data/catalog/demo_seed_stations.csv)",
            "lat": float(st["lat"]), "lng": float(st["lng"]),
            "open_time": st["open_time"], "close_time": st["close_time"], "is_24h": is_24h,
            "verified": True, "station_power_kw": float(st["station_power_kw"]),
            "service_fee_vnd": float(st["service_fee_vnd"]), "price_override_vnd_kwh": None,
            "max_session_minutes": int(st["max_session_minutes"]), "rating": None,
            "listed_network": "DEMO", "listed_port_count": len(station_ports), "listed_max_port_kw": None,
            "data_layer": "DEMO_SEED",
            "field_sources": json.dumps({key: "SIMULATED" for key in SIMULATED_FIELDS}, sort_keys=True),
            "qa_notes": "Trạm demo (SIMULATED). " + st["ly_do_gia_dinh"],
        })
        ports.extend(station_ports)
    return pd.DataFrame(stations), pd.DataFrame(ports)


def load_catalog_sources():
    survey_stations = _read_catalog_csv("survey_raw_stations.csv", STATION_NUMERIC)
    survey_ports = _read_catalog_csv("survey_raw_ports.csv", PORT_NUMERIC)
    demo_stations = _read_catalog_csv(
        "demo_seed_stations.csv", ("station_power_kw", "lat", "lng", "service_fee_vnd", "max_session_minutes"))
    demo_overrides = _read_catalog_csv("demo_seed_station_overrides.csv")
    demo_ports = _read_catalog_csv("demo_seed_ports.csv", DEMO_PORT_NUMERIC)
    for frame, name in ((demo_stations, "demo_seed_stations"), (demo_ports, "demo_seed_ports"),
                        (demo_overrides, "demo_seed_station_overrides")):
        if "source_type" in frame and (frame["source_type"] != "SIMULATED").any():
            raise CatalogDataError(f"{name}: mọi dòng DEMO_SEED phải có source_type=SIMULATED.")
    return survey_stations, survey_ports, demo_stations, demo_overrides, demo_ports


def clean_and_extract_catalogs():
    _configure_console_encoding()
    os.makedirs(DATA_DIR, exist_ok=True)
    df_models = clean_vehicle_models()
    df_models.to_csv(os.path.join(DATA_DIR, "vehicle_model_cleaned.csv"), index=False, encoding="utf-8")
    print(f"Đã xuất {len(df_models)} mẫu xe -> data/vehicle_model_cleaned.csv")

    df_stations, df_ports = build_station_catalog(*load_catalog_sources())
    df_stations.to_csv(os.path.join(DATA_DIR, "charging_station_cleaned.csv"), index=False, encoding="utf-8")
    active = df_stations[df_stations["status"] == "ACTIVE"]
    print(f"Đã xuất {len(df_stations)} trạm ({len(active)} ACTIVE) -> data/charging_station_cleaned.csv")
    missing = df_stations[df_stations[["lat", "lng"]].isna().any(axis=1)][
        ["station_id", "name", "province", "address"]].copy()
    missing["missing_fields"] = "lat,lng"
    missing.to_csv(os.path.join(DATA_DIR, "stations_missing_coordinates.csv"), index=False, encoding="utf-8")
    df_ports.to_csv(os.path.join(DATA_DIR, "port_cleaned.csv"), index=False, encoding="utf-8")
    print(f"Đã xuất {len(df_ports)} cổng ({(df_ports['status'] == 'ACTIVE').sum()} ACTIVE) -> data/port_cleaned.csv")
    return df_models, df_stations, df_ports, export_tariffs()


def export_tariffs():
    """Xuất biểu giá hạ áp EVN (chưa VAT) cho bốn cụm."""
    _configure_console_encoding()
    if len(TARIFF_SOURCE_REF) > 100:
        raise CatalogDataError("TARIFF_SOURCE_REF dài hơn 100 ký tự (giới hạn cột tariff_window.source_ref).")
    tariffs = []
    for cluster_id in (1, 2, 3, 4):
        for day_type, band, start, end, price in DEMO_TARIFF_WINDOWS:
            tariffs.append({
                "tariff_id": len(tariffs) + 1,
                "cluster_id": cluster_id,
                "day_type": day_type,
                "band": band,
                "start_time": start,
                "end_time": end,
                "price_vnd_kwh": price,
                "source_ref": TARIFF_SOURCE_REF,
                "valid_from": TARIFF_VALID_FROM,
            })

    df_tariff = pd.DataFrame(tariffs)
    df_tariff.to_csv(os.path.join(DATA_DIR, "tariff_window_cleaned.csv"), index=False, encoding="utf-8")
    print(f"Đã xuất {len(tariffs)} khung biểu giá EVN.")
    return df_tariff


def seed_tariffs(cursor, tariffs):
    """Thêm khung EVN một lần, giữ lịch sử biểu giá và ID trong DB."""
    if tariffs.empty:
        return
    # Bản seed cũ gán ID trực tiếp nên sequence có thể nằm sau các ID đã dùng.
    sync_id_sequences(cursor, {"tariff_window": "tariff_id"})
    fields = ("cluster_id", "day_type", "band", "start_time", "end_time",
              "price_vnd_kwh", "source_ref", "valid_from")
    execute_values(cursor, """
        WITH seed(cluster_id, day_type, band, start_time, end_time, price_vnd_kwh, source_ref, valid_from)
        AS (VALUES %s)
        INSERT INTO tariff_window (cluster_id, day_type, band, start_time, end_time,
                                   price_vnd_kwh, source_ref, valid_from)
        SELECT * FROM seed
        WHERE NOT EXISTS (
            SELECT 1 FROM tariff_window AS existing
            WHERE (existing.cluster_id, existing.day_type, existing.start_time,
                   existing.end_time, existing.valid_from)
                = (seed.cluster_id, seed.day_type, seed.start_time, seed.end_time, seed.valid_from)
        )
    """, tariffs.loc[:, list(fields)].itertuples(index=False, name=None),
        template="(%s, %s, %s, %s::time, %s::time, %s, %s, %s::date)")


def _seed_field_sources(cur, df_stations, df_ports):
    """Ghi nhãn nguồn của catalog CSV và gắn nhãn Mô phỏng cho trạm DEMO_SEED chỉ có trong DB."""
    execute_values(cur, """
        UPDATE charging_station AS s SET field_sources = v.sources::jsonb
        FROM (VALUES %s) AS v(station_id, sources) WHERE s.station_id = v.station_id
    """, [(int(s["station_id"]), s["field_sources"]) for _, s in df_stations.iterrows()])
    if not df_ports.empty:
        execute_values(cur, """
            UPDATE port AS p SET source_type = v.source_type
            FROM (VALUES %s) AS v(station_id, port_code, source_type)
            WHERE p.station_id = v.station_id AND p.port_code = v.port_code
        """, [(int(p["station_id"]), p["port_code"], p["source_type"]) for _, p in df_ports.iterrows()])
    # Trạm demo của scripts/demo_seed.py (SIMULATED, ID do sequence cấp).
    cur.execute("""
        UPDATE port AS p SET source_type = 'SIMULATED'
        FROM charging_station AS s
        WHERE s.station_id = p.station_id AND s.source_type = 'SIMULATED' AND p.source_type <> 'SIMULATED'
    """)
    cur.execute("""
        UPDATE charging_station SET field_sources = %s::jsonb
        WHERE source_type = 'SIMULATED' AND field_sources = '{}'::jsonb
    """, (json.dumps({key: "SIMULATED" for key in SIMULATED_FIELDS}, sort_keys=True),))


def _seed_users(cur):
    # HOST demo dùng chung danh sách với scripts/demo_seed.py để trạm khảo sát phân được chủ.
    users = list(BASE_USERS) + [("HOST", name, email, phone, 95.00) for email, name, phone in DEMO_HOSTS]
    ids = {}
    for role, name, email, phone, score in users:
        cur.execute("""
            INSERT INTO app_user (role, full_name, email, phone, reliability_score, status)
            SELECT %s, %s, %s, %s, %s, 'ACTIVE'
            WHERE NOT EXISTS (SELECT 1 FROM app_user WHERE lower(email) = %s)
            ON CONFLICT (email) DO NOTHING
        """, (role, name, email, phone, score, email))
        cur.execute("SELECT user_id, role FROM app_user WHERE lower(email) = %s", (email,))
        user_id, existing_role = cur.fetchone()
        if existing_role == role:
            ids[email] = user_id
        else:
            print(f"Giữ vai trò hiện tại của {email}; bỏ qua liên kết demo cho vai trò {role}.")
    return ids


def seed_postgres_database(df_models, df_stations, df_ports, df_tariff):
    _configure_console_encoding()
    print("Kiểm tra kết nối PostgreSQL...")
    conn = None
    cur = None
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        print("Đã kết nối PostgreSQL, đang nạp catalog...")

        # 1. Tài khoản demo (ADMIN, HOST demo từ DEMO_SEED, USER).
        user_ids = _seed_users(cur)

        # 2. grid_cluster từ data/grid_cluster.csv (trần cụm là cấu hình dự án).
        gc_path = os.path.join(DATA_DIR, "grid_cluster.csv")
        if os.path.exists(gc_path):
            df_gc = pd.read_csv(gc_path)
            for _, r in df_gc.iterrows():
                cur.execute("""
                    INSERT INTO grid_cluster (cluster_id, name, province, timezone, status, h3_index, centroid_lat, centroid_lng, grid_limit_kw)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (cluster_id) DO UPDATE SET
                        grid_limit_kw = EXCLUDED.grid_limit_kw,
                        status = EXCLUDED.status;
                """, (int(r["cluster_id"]), r["name"], r["province"], r["timezone"], r["status"],
                      r["h3_index"], float(r["centroid_lat"]), float(r["centroid_lng"]), float(r["grid_limit_kw"])))

        # 3. vehicle_model
        for _, m in df_models.iterrows():
            cur.execute("""
                INSERT INTO vehicle_model (
                    model_id, brand, model_name, vehicle_type, connector_type,
                    source_type, source_ref, battery_kwh, max_kw, max_ac_kw, max_dc_kw, standard_charger_kw, data_note
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (model_id) DO UPDATE SET
                    battery_kwh = EXCLUDED.battery_kwh,
                    max_kw = EXCLUDED.max_kw,
                    connector_type = EXCLUDED.connector_type;
            """, (int(m["model_id"]), m["brand"], m["model_name"], m["vehicle_type"], m["connector_type"],
                  m["source_type"], m["source_ref"], float(m["battery_kwh"]), float(m["max_kw"]),
                  m["max_ac_kw"] if pd.notnull(m["max_ac_kw"]) else None,
                  m["max_dc_kw"] if pd.notnull(m["max_dc_kw"]) else None,
                  m["standard_charger_kw"] if pd.notnull(m["standard_charger_kw"]) else None,
                  m["data_note"]))

        # 3b. Xe demo sau vehicle_model để thỏa khóa ngoại model_id.
        if "user1@sharegrid.vn" in user_ids:
            cur.execute("""
                INSERT INTO vehicle (vehicle_id, user_id, model_id, plate_number, nickname, default_soc_target, is_default)
                VALUES (101, %s, 2, '43A-123.45', 'VF 5 Đi Làm', 80.00, TRUE)
                ON CONFLICT (vehicle_id) DO NOTHING;
            """, (user_ids["user1@sharegrid.vn"],))

        # 4. charging_station (SURVEY_RAW + DEMO_SEED)
        for _, s in df_stations.iterrows():
            has_coords = (
                pd.notnull(s["lat"])
                and pd.notnull(s["lng"])
                and math.isfinite(float(s["lat"]))
                and math.isfinite(float(s["lng"]))
            )
            loc_sql = "ST_SetSRID(ST_MakePoint(%s, %s), 4326)" if has_coords else "NULL"
            # Giờ, chủ trạm, loại xe và trạng thái lấy theo catalog mới cả khi nạp lại DB cũ.
            sql = f"""
                INSERT INTO charging_station (
                    station_id, cluster_id, owner_id, name, address, province, area_label,
                    supported_vehicle_type, status, ocpp_id, phone, osm_id, source_type, source_ref,
                    lat, lng, location, open_time, close_time, is_24h, verified,
                    station_power_kw, service_fee_vnd, max_session_minutes, rating, listed_network,
                    listed_port_count, listed_max_port_kw, qa_notes
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, {loc_sql}, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (station_id) DO UPDATE SET
                    cluster_id = EXCLUDED.cluster_id,
                    owner_id = EXCLUDED.owner_id,
                    supported_vehicle_type = EXCLUDED.supported_vehicle_type,
                    status = EXCLUDED.status,
                    verified = EXCLUDED.verified,
                    lat = EXCLUDED.lat,
                    lng = EXCLUDED.lng,
                    location = EXCLUDED.location,
                    open_time = EXCLUDED.open_time,
                    close_time = EXCLUDED.close_time,
                    is_24h = EXCLUDED.is_24h,
                    station_power_kw = EXCLUDED.station_power_kw,
                    service_fee_vnd = EXCLUDED.service_fee_vnd,
                    max_session_minutes = EXCLUDED.max_session_minutes,
                    listed_port_count = EXCLUDED.listed_port_count,
                    rating = EXCLUDED.rating,
                    qa_notes = EXCLUDED.qa_notes;
            """
            params = [
                int(s["station_id"]), int(s["cluster_id"]), user_ids.get(s["owner_email"]),
                s["name"], s["address"], s["province"], s["area_label"],
                s["supported_vehicle_type"], s["status"], s["ocpp_id"], s["phone"], s["osm_id"],
                s["source_type"], s["source_ref"],
                float(s["lat"]) if has_coords else None,
                float(s["lng"]) if has_coords else None,
            ]
            if has_coords:
                params.extend([float(s["lng"]), float(s["lat"])])
            params.extend([
                s["open_time"], s["close_time"], bool(s["is_24h"]), bool(s["verified"]),
                float(s["station_power_kw"]), float(s["service_fee_vnd"]), int(s["max_session_minutes"]),
                float(s["rating"]) if pd.notnull(s["rating"]) else None,
                s["listed_network"],
                int(s["listed_port_count"]) if pd.notnull(s["listed_port_count"]) else None,
                float(s["listed_max_port_kw"]) if pd.notnull(s["listed_max_port_kw"]) else None,
                s["qa_notes"]
            ])
            cur.execute(sql, tuple(params))

        # 5. port: một cổng = một chỗ sạc một xe. Cổng cũ không còn trong catalog chuyển OFFLINE.
        for _, p in df_ports.iterrows():
            cur.execute("""
                INSERT INTO port (port_id, station_id, port_code, connector_type, control_type, status, min_power_kw, max_power_kw)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT ON CONSTRAINT uk_station_port_code DO UPDATE SET
                    connector_type = EXCLUDED.connector_type,
                    control_type = EXCLUDED.control_type,
                    status = EXCLUDED.status,
                    min_power_kw = EXCLUDED.min_power_kw,
                    max_power_kw = EXCLUDED.max_power_kw;
            """, (int(p["port_id"]), int(p["station_id"]), p["port_code"], p["connector_type"],
                  p["control_type"], p["status"], float(p["min_power_kw"]), float(p["max_power_kw"])))
        codes = {int(sid): list(group["port_code"]) for sid, group in df_ports.groupby("station_id")} \
            if not df_ports.empty else {}
        for sid in (int(v) for v in df_stations.get("station_id", [])):
            cur.execute(
                "UPDATE port SET status = 'OFFLINE' WHERE station_id = %s AND NOT (port_code = ANY(%s))",
                (sid, codes.get(sid, [])),
            )

        seed_tariffs(cur, df_tariff)
        sync_id_sequences(cur, SEEDED_ID_KEYS)
        # DEMO_SEED (SIMULATED) sau khi đẩy sequence: dòng demo lấy ID mới, không đụng ID khảo sát.
        seed_demo_catalog(cur, user_ids.get("user1@sharegrid.vn"))
        _seed_field_sources(cur, df_stations, df_ports)

        conn.commit()
    except Exception as e:
        if conn is not None:
            try:
                conn.rollback()
            except Exception as rollback_error:
                print(f"Rollback PostgreSQL thất bại: {rollback_error}", file=sys.stderr)
        print(
            f"Không thể nạp catalog vào PostgreSQL tại {DB_CONFIG['host']}:{DB_CONFIG['port']}: {e}",
            file=sys.stderr,
        )
        sys.exit(1)
    finally:
        if cur is not None:
            cur.close()
        if conn is not None:
            conn.close()

    print("Nạp dữ liệu vào PostgreSQL thành công.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tariffs-only", action="store_true", help="Chỉ xuất và nạp tariff_window.")
    parser.add_argument("--csv-only", action="store_true", help="Chỉ xuất CSV vào data/, không nạp PostgreSQL.")
    args = parser.parse_args()
    if args.tariffs_only:
        tariffs = export_tariffs()
        with closing(psycopg2.connect(**DB_CONFIG)) as conn, conn, conn.cursor() as cursor:
            seed_tariffs(cursor, tariffs)
    else:
        try:
            catalogs = clean_and_extract_catalogs()
        except CatalogDataError as error:
            print(f"Lỗi dữ liệu catalog: {error}", file=sys.stderr)
            sys.exit(2)
        if not args.csv_only:
            seed_postgres_database(*catalogs)
