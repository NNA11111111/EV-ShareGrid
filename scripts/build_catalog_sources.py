"""Dựng hai bảng nguồn catalog EV-A02: SURVEY_RAW và DEMO_SEED.

SURVEY_RAW chỉ chứa dữ liệu khảo sát (không suy đoán): 107 trạm của
TASK02 (18/11/2026), cột theo sheet `Tram` của file mẫu TASK02, kết quả tra
Đợt 1 ngày 11/12/2026 (`DOT1_LOOKUP`), kết quả tra Đợt 2–3 cùng ngày
(`data/catalog/tra_cuu_dot2_dot3_2026-12-11.csv`, mỗi dòng một nhóm đầu sạc,
chép từ trang `link_chi_tiet`) và cấu hình cổng niêm yết của file v6
(17/11/2026) cho trạm chưa tra lại.
DEMO_SEED chứa cấu hình giả định cho demo/benchmark, mọi dòng gắn
`source_type = SIMULATED` kèm `ly_do_gia_dinh`.

Chạy lại khi file nguồn đổi: `python scripts/build_catalog_sources.py`.
Kết quả: `data/catalog/*.csv` (đầu vào của `scripts/import_catalog.py`) và
`docs/dataofanh/EV_A02_SURVEY_RAW.xlsx`, `docs/dataofanh/EV_A02_DEMO_SEED.xlsx`.
"""

import os
import sys

import pandas as pd

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from scripts.import_catalog import ensure_no_date_cells, read_xlsx_sheet  # noqa: E402

DATAOFANH = os.path.join(BASE_DIR, "docs", "dataofanh")
CATALOG_DIR = os.path.join(BASE_DIR, "data", "catalog")
TASK02 = os.path.join(DATAOFANH, "EV_ShareGrid_TASK02_ChargingStations_DaNang_Plus4Cities_2026-11-18.xlsx")
# File mẫu Phần A (cột dot/cum/link_chi_tiet). Không bắt buộc: thiếu thì dot/cum để trống.
MAU = os.environ.get("EV_TASK02_MAU_XLSX", os.path.join(DATAOFANH, "TASK02_bo_sung_du_lieu_tram_MAU.xlsx"))
V6 = os.path.join(BASE_DIR, "docs", "EV_ShareGrid_DaNang_v6_PUBLIC_SOURCES_2026-11-17.xlsm")
LOOKUP_DATE = "2026-12-11"

TRAM_COLUMNS = [
    "dot", "station_id", "cum", "ten", "dia_chi", "province", "link_chi_tiet",
    "so_cong_niem_yet_cu", "kw_cong_lon_nhat_cu", "trang_thai_thuc_te", "loai_xe_phuc_vu",
    "mo_24h", "gio_mo", "gio_dong", "gio_toa_nha_hoac_bai_xe", "so_o_to_sac_cung_luc_toi_da",
    "cong_suat_toan_tram_kw", "gia_sac_vnd_kwh", "phi_chiem_cho", "lat_xac_nhan", "lng_xac_nhan",
    "nguon", "ngay_kiem_tra", "muc_do_tin_cay", "bang_chung", "ghi_chu",
    # Cột bổ sung của SURVEY_RAW (mục 3.3 kế hoạch EV-A02).
    "lat_tham_khao", "lng_tham_khao", "coord_source", "ready_for_db", "source_quality",
    "source_type", "source_ref", "listed_network", "hours_listed", "ma_tram_nguon",
    "legacy_station_id", "area_label",
]
CONG_COLUMNS = [
    "station_id", "ten_tram", "loai_dau", "loai_dau_nguon", "dong_dien", "cong_suat_kw",
    "so_luong", "so_xe_sac_cung_luc", "danh_cho", "nguon", "ngay_kiem_tra", "muc_do_tin_cay",
    "bang_chung", "ghi_chu", "generated_from_count",
]

SOCKET = "Ổ cắm điện thông thường"
# Kết quả tra từng trang `link_chi_tiet` ngày 11/12/2026 (Đợt 1, 15 trạm ACTIVE cũ).
# Chỉ ghi điều trang hiển thị; trang không nói số xe sạc cùng lúc nên để trống.
DOT1_LOOKUP = {
    2: ("C.DNA0163", 16.062574, 108.157478, "CO",
        [("CCS2", "DC", 120, 20), ("CCS2", "DC", 60, 6), ("CCS2", "DC", 20, 4), (SOCKET, "", 3.5, 31)]),
    3: ("C.DNA0158", 16.069363, 108.15876, "CO",
        [("CCS2", "DC", 120, 20), ("CCS2", "DC", 20, 5), (SOCKET, "", 3.5, 25)]),
    8: ("C.DNA0204", 16.035824, 108.231697, "CO",
        [("CCS2", "DC", 120, 14), ("CCS2", "DC", 60, 2), (SOCKET, "", 3.5, 16)]),
    11: ("C.DNA0199", 16.030956, 108.212563, "CO",
         [("CCS2", "DC", 120, 8), ("CCS2", "DC", 60, 2), ("Type2", "AC", 7, 2)]),
    12: ("C.DNA10231", 16.020214, 108.229385, "CO",
         [("CCS2", "DC", 120, 6), ("CCS2", "DC", 30, 1), ("Type2", "AC", 7, 6)]),
    13: ("C.DNA0123", 16.048859, 108.221069, "CO", [("CCS2", "DC", 150, 10)]),
    14: ("C.DNA0174", 16.017126, 108.22934, "CO", [("CCS2", "DC", 120, 8), ("CCS2", "DC", 60, 2)]),
    15: ("C.DNA10094", 16.098276, 108.141502, "CO", [("CCS2", "DC", 60, 8), ("Type2", "AC", 7, 8)]),
    5: ("C.DNA10619", 16.103148, 108.261871, "CO",
        [("CCS2", "DC", 120, 18), ("CCS2", "DC", 60, 2), (SOCKET, "", 3.5, 18)]),
    6: ("C.DNA0178", 15.97822, 108.265877, "CO",
        [("CCS2", "DC", 120, 16), ("CCS2", "DC", 60, 2), ("Type2", "AC", 7, 8), (SOCKET, "", 3.5, 8)]),
    9: ("C.DNA00114", 15.978609, 108.260933, "CO",
        [("CCS2", "DC", 120, 12), ("CCS2", "DC", 60, 4), (SOCKET, "", 3.5, 6)]),
    # EV MAP: chỉ có "Loại sạc (theo nguồn)" và công suất, không có số cổng hay giờ mở cửa.
    20: ("", 16.07231, 108.23298, "KHONG_RO", [("", "", 120, None, "Siêu nhanh 120KW - 1")]),
    21: ("", 16.05093, 108.23788, "KHONG_RO", [("", "", 120, None, "Siêu nhanh 120KW - 1")]),
    22: ("", 16.07142, 108.23017, "KHONG_RO", [("", "", 360, None, "Siêu nhanh 250KW - 360KW")]),
    26: ("", 16.05939, 108.20534, "KHONG_RO", [("", "", 120, None, "Siêu nhanh 120KW - 1")]),
}
V6_CONNECTOR = {"CCS2": "CCS2", "Type 2": "Type2", SOCKET: SOCKET}

# Kết quả tra Đợt 2–3 (76 trạm) ngày 11/12/2026: một dòng mỗi nhóm đầu sạc; trạm không có nhóm nào
# (trang lỗi, ô trống, không thấy trạm) có một dòng với các cột nhóm để trống.
DOT23_LOOKUP_CSV = os.path.join(CATALOG_DIR, "tra_cuu_dot2_dot3_2026-12-11.csv")
DOT23_LOOKUP_DATE = "2026-12-11"
LOOKUP_STATION_FIELDS = [
    "trang_nguon", "site", "loai_trang", "doc_duoc", "tim_thay", "ma_tram_nguon", "ten_nguon", "dia_chi_nguon",
    "gio_nguon", "mo_24h", "lat", "lng", "coord_source", "trang_thai_nguon", "trang_thai_thuc_te",
    "loai_xe_phuc_vu", "muc_do_tin_cay", "ghi_chu_tram",
]
LOOKUP_GROUP_FIELDS = [
    "loai_dau_nguon", "loai_dau", "dong_dien", "cong_suat_kw", "so_luong", "danh_cho", "nguyen_van", "ghi_chu_cong",
]
LOOKUP_ENUMS = {
    "doc_duoc": {"CO", "KHONG"}, "tim_thay": {"CO", "KHONG"},
    "loai_trang": {"CHI_TIET", "DANH_SACH", "TIM_KIEM"},
    "mo_24h": {"", "CO", "KHONG", "KHONG_RO"},
    "trang_thai_thuc_te": {"", "DANG_HOAT_DONG", "TAM_NGUNG", "DANG_XAY", "KHONG_TIM_THAY"},
    "loai_xe_phuc_vu": {"", "O_TO", "XE_MAY", "CA_HAI"},
    "muc_do_tin_cay": {"NIEM_YET", "NHA_VAN_HANH", "TAI_CHO", "KHONG_RO"},
}
LOOKUP_GROUP_ENUMS = {
    "loai_dau": {"CCS2", "Type2", "CHAdeMO", "O_CAM_XE_MAY", "KHAC"},
    "dong_dien": {"", "DC", "AC"},
    "danh_cho": {"", "O_TO", "XE_MAY"},
}


class SurveyLookupError(ValueError):
    """CSV tra cứu sai định dạng; dừng thay vì ghi dữ liệu khảo sát sai."""


def _lookup_number(value, column, sid, integer=False):
    if value == "":
        return ""
    try:
        number = float(value)
    except ValueError:
        raise SurveyLookupError(f"Trạm {sid}: {column}={value!r} không phải số.") from None
    if number < 0 or (integer and not number.is_integer()):
        raise SurveyLookupError(f"Trạm {sid}: {column}={value!r} không hợp lệ.")
    return int(number) if integer else number


def load_lookup_csv(path):
    """Đọc CSV tra cứu thành {station_id: {"station": {...}, "groups": [...]}} và kiểm tra định dạng.

    Cột trạm phải giống nhau ở mọi dòng của cùng trạm; trang không đọc được thì không được có số liệu.
    """
    frame = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")
    missing = {"station_id", *LOOKUP_STATION_FIELDS, *LOOKUP_GROUP_FIELDS} - set(frame.columns)
    if missing:
        raise SurveyLookupError(f"{os.path.basename(path)} thiếu cột: {sorted(missing)}")
    result = {}
    for _, line in frame.iterrows():
        sid = int(line["station_id"])
        station = {column: line[column].strip() for column in LOOKUP_STATION_FIELDS}
        for column, allowed in LOOKUP_ENUMS.items():
            if station[column] not in allowed:
                raise SurveyLookupError(f"Trạm {sid}: {column}={station[column]!r} ngoài {sorted(allowed)}.")
        station["lat"] = _lookup_number(station["lat"], "lat", sid)
        station["lng"] = _lookup_number(station["lng"], "lng", sid)
        if (station["lat"] == "") != (station["lng"] == "") or (station["lat"] != "" and not station["coord_source"]):
            raise SurveyLookupError(f"Trạm {sid}: tọa độ phải có đủ lat, lng và coord_source.")
        entry = result.setdefault(sid, {"station": station, "groups": []})
        if entry["station"] != station:
            raise SurveyLookupError(f"Trạm {sid}: các dòng ghi thông tin trạm khác nhau.")
        group = {column: line[column].strip() for column in LOOKUP_GROUP_FIELDS}
        if not any(group[c] for c in ("loai_dau", "cong_suat_kw", "so_luong")):
            continue
        for column, allowed in LOOKUP_GROUP_ENUMS.items():
            if group[column] not in allowed:
                raise SurveyLookupError(f"Trạm {sid}: {column}={group[column]!r} ngoài {sorted(allowed)}.")
        group["cong_suat_kw"] = _lookup_number(group["cong_suat_kw"], "cong_suat_kw", sid)
        group["so_luong"] = _lookup_number(group["so_luong"], "so_luong", sid, integer=True)
        entry["groups"].append(group)
    for sid, entry in result.items():
        station = entry["station"]
        if station["doc_duoc"] == "KHONG" or station["tim_thay"] == "KHONG":
            data = [station[c] for c in ("mo_24h", "lat", "trang_thai_thuc_te", "loai_xe_phuc_vu", "ma_tram_nguon")]
            if any(value != "" for value in data) or entry["groups"] or station["muc_do_tin_cay"] != "KHONG_RO":
                raise SurveyLookupError(f"Trạm {sid}: trang không đọc được/không thấy trạm nhưng vẫn có số liệu.")
    return result


def _apply_lookup(row, ports, sid, name, entry, lookup_date):
    """Ghi kết quả tra một trạm (CSV tra cứu) vào dòng Tram và các dòng Cong_sac."""
    station = entry["station"]
    url = station["trang_nguon"]
    source = f"{station['site']}: {url}"
    notes = [station["ghi_chu_tram"]]
    if station["ten_nguon"]:
        notes.append(f"Tên trên trang: '{station['ten_nguon']}'.")
    if station["dia_chi_nguon"]:
        notes.append(f"Địa chỉ trên trang: '{station['dia_chi_nguon']}'.")
    row.update({
        "trang_thai_thuc_te": station["trang_thai_thuc_te"], "loai_xe_phuc_vu": station["loai_xe_phuc_vu"],
        "mo_24h": station["mo_24h"], "nguon": source, "ngay_kiem_tra": lookup_date,
        "muc_do_tin_cay": station["muc_do_tin_cay"], "bang_chung": url, "ma_tram_nguon": station["ma_tram_nguon"],
        "ghi_chu": " ".join(note for note in notes if note),
    })
    if station["lat"] != "":
        row.update({"lat_xac_nhan": station["lat"], "lng_xac_nhan": station["lng"],
                    "coord_source": station["coord_source"]})
    for group in entry["groups"]:
        note = group["ghi_chu_cong"]
        if group["nguyen_van"]:
            note = f"{note} Nguyên văn trên trang: '{group['nguyen_van']}'.".strip()
        ports.append({
            "station_id": sid, "ten_tram": name, "loai_dau": group["loai_dau"],
            "loai_dau_nguon": group["loai_dau_nguon"] or "không ghi",
            "dong_dien": group["dong_dien"], "cong_suat_kw": group["cong_suat_kw"],
            "so_luong": group["so_luong"], "so_xe_sac_cung_luc": "", "danh_cho": group["danh_cho"],
            "nguon": source, "ngay_kiem_tra": lookup_date, "muc_do_tin_cay": station["muc_do_tin_cay"],
            "bang_chung": url, "ghi_chu": note, "generated_from_count": False,
        })


def _blank(value):
    return "" if value is None or (isinstance(value, float) and pd.isna(value)) else value


def build_survey_raw():
    task02 = read_xlsx_sheet(TASK02, "charging_station")
    mau = (read_xlsx_sheet(MAU, "Tram").set_index("station_id") if os.path.exists(MAU)
           else pd.DataFrame(columns=["dot", "cum", "link_chi_tiet"]))
    v6_ports = read_xlsx_sheet(V6, "PortConfigurations")
    ensure_no_date_cells(task02, ["lat", "lng", "listed_port_count", "listed_max_port_kw"], "TASK02")
    ensure_no_date_cells(v6_ports, ["rated_kw_per_port", "ports_listed"], "v6 PortConfigurations")
    dot23 = load_lookup_csv(DOT23_LOOKUP_CSV)
    overlap = set(dot23) & set(DOT1_LOOKUP)
    if overlap:
        raise SurveyLookupError(f"Trạm {sorted(overlap)} có cả trong DOT1_LOOKUP và CSV tra Đợt 2–3.")

    stations, ports = [], []
    for _, st in task02.iterrows():
        sid = int(st["station_id"])
        mau_row = mau.loc[sid] if sid in mau.index else None
        lookup = DOT1_LOOKUP.get(sid)
        url = _blank(mau_row["link_chi_tiet"]) if mau_row is not None else _blank(st["site_detail_url"])
        row = {column: "" for column in TRAM_COLUMNS}
        row.update({
            "dot": int(mau_row["dot"]) if mau_row is not None else "",
            "station_id": sid,
            "cum": int(mau_row["cum"]) if mau_row is not None else "",
            "ten": st["name"], "dia_chi": st["address"], "province": st["province"],
            "link_chi_tiet": url or _blank(st["source_ref"]),
            "so_cong_niem_yet_cu": _blank(st["listed_port_count"]),
            "kw_cong_lon_nhat_cu": _blank(st["listed_max_port_kw"]),
            "lat_tham_khao": _blank(st["lat"]), "lng_tham_khao": _blank(st["lng"]),
            "coord_source": f"TASK02 18/11/2026 ({_blank(st['verification_status'])}), tọa độ tham khảo",
            "source_quality": _blank(st["source_quality"]),
            "source_type": _blank(st["source_type"]), "source_ref": _blank(st["source_ref"]),
            "listed_network": _blank(st["listed_network"]), "hours_listed": _blank(st["hours_listed"]),
            "legacy_station_id": _blank(st["legacy_station_id"]), "area_label": _blank(st["area_label"]),
        })
        if lookup:
            code, lat, lng, open_24h, groups = lookup
            site = "tramev.vn" if "tramev" in url else "evmap.io.vn"
            car_rows = [g for g in groups if g[0] != SOCKET]
            row.update({
                # Trạm có trên bản đồ niêm yết của mạng VinFast; trang không có trạng thái thời gian thực.
                "trang_thai_thuc_te": "DANG_HOAT_DONG",
                "loai_xe_phuc_vu": "O_TO" if site == "evmap.io.vn" else "",
                "mo_24h": open_24h,
                "lat_xac_nhan": lat, "lng_xac_nhan": lng,
                "nguon": f"{site}: {url}", "ngay_kiem_tra": LOOKUP_DATE, "muc_do_tin_cay": "NIEM_YET",
                "bang_chung": url, "ma_tram_nguon": code,
                "coord_source": ("tramev.vn (liên kết Chỉ đường Google Maps)" if site == "tramev.vn"
                                 else "evmap.io.vn (mục Toạ độ)"),
                "ghi_chu": (
                    "Trang ghi 'Mở cửa 24/7' (niêm yết, không bảo đảm khả dụng 24/7). " if open_24h == "CO"
                    else "Trang không có giờ mở cửa. "
                ) + "Trang đếm 'cổng sạc', không nói số xe sạc cùng lúc; không có trạng thái thời gian thực." + (
                    " Ổ cắm thông thường 3,5 kW: trang không ghi dành cho ô tô hay xe máy."
                    if any(g[0] == SOCKET for g in groups) else ""),
            })
            if site == "tramev.vn" and car_rows:
                row["loai_xe_phuc_vu"] = ""  # Trang không ghi rõ; không suy đoán.
            for group in groups:
                kind, current, kw, count = group[:4]
                note = group[4] if len(group) > 4 else ""
                ports.append({
                    "station_id": sid, "ten_tram": st["name"],
                    "loai_dau": "KHAC" if kind in (SOCKET, "") else kind,
                    "loai_dau_nguon": kind if kind else "không ghi",
                    "dong_dien": current, "cong_suat_kw": kw,
                    "so_luong": "" if count is None else count, "so_xe_sac_cung_luc": "",
                    "danh_cho": "O_TO" if site == "evmap.io.vn" else ("" if kind == SOCKET else "O_TO"),
                    "nguon": f"{site}: {url}", "ngay_kiem_tra": LOOKUP_DATE, "muc_do_tin_cay": "NIEM_YET",
                    "bang_chung": url,
                    "ghi_chu": (f"Loại sạc (theo nguồn): {note}; trang ghi chưa có số cổng sạc; "
                                "trang mô tả 'trạm sạc ô tô điện VinFast'." if note
                                else "Số 'cổng sạc' theo trang; không rõ trụ 1 hay 2 đầu, số xe cùng lúc chưa biết."),
                    "generated_from_count": False,
                })
        elif sid in dot23:
            if dot23[sid]["station"]["trang_nguon"] != row["link_chi_tiet"]:
                raise SurveyLookupError(
                    f"Trạm {sid}: trang đã tra {dot23[sid]['station']['trang_nguon']} khác link_chi_tiet "
                    f"{row['link_chi_tiet']}.")
            _apply_lookup(row, ports, sid, st["name"], dot23[sid], DOT23_LOOKUP_DATE)
        else:
            legacy = _blank(st["legacy_station_id"])
            for _, config in v6_ports[v6_ports["station_id"] == legacy].iterrows():
                kind = V6_CONNECTOR.get(str(config["connector_type"]).strip(), str(config["connector_type"]))
                ports.append({
                    "station_id": sid, "ten_tram": st["name"],
                    "loai_dau": "KHAC" if kind == SOCKET else kind, "loai_dau_nguon": config["connector_type"],
                    "dong_dien": "DC" if config["charge_mode"] == "DC" else ("AC" if config["charge_mode"] == "AC" else ""),
                    "cong_suat_kw": config["rated_kw_per_port"], "so_luong": config["ports_listed"],
                    "so_xe_sac_cung_luc": "", "danh_cho": "" if kind == SOCKET else "O_TO",
                    "nguon": f"v6 PortConfigurations {config['config_id']}: {config['source_url']}",
                    "ngay_kiem_tra": str(config["source_date"])[:10], "muc_do_tin_cay": "NIEM_YET",
                    "bang_chung": config["source_url"],
                    "ghi_chu": f"evidence_level={config['evidence_level']}; chưa tra lại trong Đợt 1.",
                    "generated_from_count": False,
                })
        has_coords = row["lat_xac_nhan"] != "" or row["lat_tham_khao"] != ""
        has_car = any(p["station_id"] == sid and p["danh_cho"] == "O_TO" for p in ports)
        row["ready_for_db"] = bool(row["trang_thai_thuc_te"] == "DANG_HOAT_DONG" and has_coords and has_car)
        stations.append(row)
    ports_frame = pd.DataFrame(ports, columns=CONG_COLUMNS)
    # Ghi kW thống nhất dạng số thực (120.0), kể cả khi có ô trống từ trang không ghi công suất.
    ports_frame["cong_suat_kw"] = ports_frame["cong_suat_kw"].map(lambda v: "" if v == "" else float(v))
    return pd.DataFrame(stations, columns=TRAM_COLUMNS), ports_frame


# Phân trạm khảo sát cho HOST demo; trạm không có trong bảng thuộc host1.
STATION_OWNERS = {
    "host1@sharegrid.vn": [2, 3, 8, 11, 12, 4, 7],
    "host2@sharegrid.vn": [13, 14, 15, 26, 23, 25],
    "host3@sharegrid.vn": [5, 6, 9, 10],
    "host4@sharegrid.vn": [20, 21, 22, 16, 17, 18, 19, 24],
}
DOT1_IDS = sorted(DOT1_LOOKUP)
# Trạm Đợt 2–3 đủ điều kiện (ready_for_db) sau lượt tra 11/12/2026, người dùng đồng ý kích hoạt sau khi benchmark
# EV-N07 xong (12/12/2026). Cổng theo cùng quy tắc DEMO_SEED của Đợt 1.
DOT23_ACTIVATE = [4, 7, 10, 16, 17, 18, 19, 23, 24, 25]
DEMO_PORT_IDS = sorted(DOT1_IDS + DOT23_ACTIVATE)
# Quy tắc số xe do người dùng cung cấp ngày 11/12/2026: trụ VinFast thường sạc được 2 xe cùng lúc; nguồn
# niêm yết đếm "cổng sạc" (đầu sạc), tức mỗi trụ 2 cổng, mỗi cổng sạc 1 xe. Đây là quy tắc chung, không phải số
# khảo sát từng trạm, nên SURVEY_RAW vẫn để trống so_xe_sac_cung_luc.
REASON_COUNT = ("Số xe sạc cùng lúc chưa khảo sát từng trạm. Quy tắc người dùng cung cấp 11/12/2026: trụ VinFast "
                "thường sạc được 2 xe cùng lúc; tramev.vn (11/12/2026) đếm 'cổng sạc' (đầu sạc), tức mỗi trụ 2 cổng, "
                "mỗi cổng sạc 1 xe. Giả định 1 cổng niêm yết = 1 xe cùng lúc; số cổng giữ đúng số niêm yết.")
REASON_SOCKET = ("Ổ cắm thông thường 3,5 kW niêm yết, nguồn không ghi loại xe; giả định phục vụ xe máy "
                 "(AC_HOME, bật/tắt 1,0 kW theo bộ sạc 1.000 W của xe máy VinFast trong vehicle_model).")
REASON_EVMAP = ("EV MAP chỉ ghi loại sạc và công suất, chưa có số cổng; giả định 1 cổng CCS2 để trạm "
                "đặt được trong demo.")

# Bãi mẫu: tên trung tính, tọa độ mô phỏng, không trùng trạm demo của scripts/demo_seed.py.
# HOST demo host2–host4 khai báo trong scripts/demo_seed.py (DEMO_HOSTS).
DEMO_STATIONS = [
    dict(station_id=901, cluster_id=1, owner_email="host1@sharegrid.vn",
         name="Bãi xe Campus mẫu (Mô phỏng)", address="Địa chỉ mô phỏng – khu campus, Hải Châu, Đà Nẵng",
         lat=16.0610, lng=108.2130, open_time="06:00", close_time="22:00", is_24h=False,
         station_power_kw=80, service_fee_vnd=5000, max_session_minutes=960,
         huong_b=True,
         ly_do_gia_dinh=("Bãi mẫu Hướng B (campus): 16 cổng Type2 11 kW + 40 ổ xe máy, trần trạm 80 kW cấu hình "
                         "(nhỏ hơn tổng kW cổng để bộ lập lịch phải chia). Hai phân vùng ô tô/xe máy riêng, "
                         "≤ 25 ô tô và ≤ 50 xe máy mỗi khu, trụ ≤ 22 kW (TT 31/2026/TT-BXD mục 2.10.2.1). "
                         "Giờ hành chính 06:00–22:00.")),
    dict(station_id=902, cluster_id=1, owner_email="host2@sharegrid.vn",
         name="Bãi xe cơ quan mẫu (Mô phỏng)", address="Địa chỉ mô phỏng – khu văn phòng, Thanh Khê, Đà Nẵng",
         lat=16.0662, lng=108.1885, open_time="06:00", close_time="22:00", is_24h=False,
         station_power_kw=40, service_fee_vnd=5000, max_session_minutes=960, huong_b=True,
         ly_do_gia_dinh="Bãi cơ quan giờ hành chính 06:00–22:00: 8 cổng Type2 7,4 kW + 20 ổ xe máy, trần 40 kW cấu hình."),
    dict(station_id=903, cluster_id=2, owner_email="host3@sharegrid.vn",
         name="Bãi xe máy mẫu (Mô phỏng)", address="Địa chỉ mô phỏng – bãi xe máy, Ngũ Hành Sơn, Đà Nẵng",
         lat=16.0105, lng=108.2530, open_time="06:00", close_time="22:00", is_24h=False,
         station_power_kw=30, service_fee_vnd=2000, max_session_minutes=960, huong_b=True,
         ly_do_gia_dinh="Bãi xe máy giờ hành chính: 50 ổ AC_HOME 1,0 kW (≤ 50 xe máy một phân vùng), trần 30 kW cấu hình."),
    dict(station_id=904, cluster_id=2, owner_email="host4@sharegrid.vn",
         name="Bãi xe chung cư mẫu (Mô phỏng)", address="Địa chỉ mô phỏng – tầng hầm chung cư, Sơn Trà, Đà Nẵng",
         lat=16.0870, lng=108.2330, open_time="00:00", close_time="23:59", is_24h=True,
         station_power_kw=50, service_fee_vnd=5000, max_session_minutes=960, huong_b=True,
         ly_do_gia_dinh=("Bãi chung cư 24h (sạc qua đêm): 12 cổng Type2 7,4 kW + 30 ổ xe máy, trần 50 kW cấu hình; "
                         "trụ hầm ≤ 22 kW theo TT 31/2026/TT-BXD mục 2.10.2.1 k).")),
]
DEMO_PORT_GROUPS = {
    901: [("Type2", 11.0, 16), ("AC_HOME", 1.0, 40)],
    902: [("Type2", 7.4, 8), ("AC_HOME", 1.0, 20)],
    903: [("AC_HOME", 1.0, 50)],
    904: [("Type2", 7.4, 12), ("AC_HOME", 1.0, 30)],
}


def _port_group(station_id, connector, kw, count, reason, zone):
    continuous = connector != "AC_HOME"
    return {
        "station_id": station_id, "connector_type": connector,
        "control_type": "CONTINUOUS" if continuous else "ON_OFF_SWITCH",
        "min_power_kw": (2.0 if connector in ("CCS2", "CHAdeMO") else 1.4) if continuous else kw,
        "max_power_kw": kw, "so_cong": count, "danh_cho": "XE_MAY" if connector == "AC_HOME" else "O_TO",
        "phan_vung": zone, "source_type": "SIMULATED", "ly_do_gia_dinh": reason,
    }


def build_demo_seed(survey_ports):
    owner_of = {sid: email for email, ids in STATION_OWNERS.items() for sid in ids}
    overrides = pd.DataFrame([
        {"station_id": sid, "owner_email": owner_of.get(sid, "host1@sharegrid.vn"),
         "admin_duyet_demo": True, "source_type": "SIMULATED",
         "ly_do_gia_dinh": ("ADMIN duyệt cho demo (verified=TRUE) dù nguồn chỉ là niêm yết: nếu áp đúng quy tắc "
                            "verified chỉ khi TAI_CHO/NHA_VAN_HANH thì cụm 1–2 không còn trạm khảo sát nào đặt được. "
                            "Độ tin cậy thật thể hiện ở field_sources.")}
        for sid in DEMO_PORT_IDS
    ])
    port_rows = []
    for sid in DEMO_PORT_IDS:
        rows = survey_ports[survey_ports["station_id"] == sid]
        for _, survey in rows.iterrows():
            if survey["loai_dau"] == "KHAC" and survey["loai_dau_nguon"] != SOCKET and survey["so_luong"] != "":
                raise SurveyLookupError(f"Trạm {sid}: nhóm cổng không rõ loại đầu nhưng có số cổng; cần quy tắc riêng.")
            if survey["loai_dau_nguon"] == SOCKET:
                port_rows.append(_port_group(sid, "AC_HOME", 1.0, int(survey["so_luong"]), REASON_SOCKET, "XE_MAY"))
            elif survey["so_luong"] == "" or pd.isna(survey["so_luong"]):
                kw = 250.0 if float(survey["cong_suat_kw"]) > 250 else float(survey["cong_suat_kw"])
                reason = REASON_EVMAP + (" Trang ghi 250–360 kW; lấy 250 kW." if kw == 250.0 else "")
                port_rows.append(_port_group(sid, "CCS2", kw, 1, reason, "O_TO"))
            else:
                port_rows.append(_port_group(sid, survey["loai_dau"], float(survey["cong_suat_kw"]),
                                             int(survey["so_luong"]), REASON_COUNT, "O_TO"))
    for station in DEMO_STATIONS:
        for connector, kw, count in DEMO_PORT_GROUPS[station["station_id"]]:
            zone = "XE_MAY" if connector == "AC_HOME" else "O_TO"
            port_rows.append(_port_group(station["station_id"], connector, kw, count,
                                         "Cấu hình bãi demo: " + station["name"], zone))
    stations = pd.DataFrame([{**s, "source_type": "SIMULATED", "province": "Đà Nẵng"} for s in DEMO_STATIONS])
    return stations, overrides, pd.DataFrame(port_rows)


def main():
    os.makedirs(CATALOG_DIR, exist_ok=True)
    survey_stations, survey_ports = build_survey_raw()
    ready = set(survey_stations.loc[survey_stations["ready_for_db"].astype(bool), "station_id"].astype(int))
    if not set(DOT23_ACTIVATE) <= ready:
        raise SurveyLookupError(f"Trạm kích hoạt chưa đủ điều kiện: {sorted(set(DOT23_ACTIVATE) - ready)}")
    demo_stations, overrides, demo_ports = build_demo_seed(survey_ports)
    outputs = {
        "survey_raw_stations.csv": survey_stations, "survey_raw_ports.csv": survey_ports,
        "demo_seed_stations.csv": demo_stations,
        "demo_seed_station_overrides.csv": overrides, "demo_seed_ports.csv": demo_ports,
    }
    for name, frame in outputs.items():
        frame.to_csv(os.path.join(CATALOG_DIR, name), index=False, encoding="utf-8")
        print(f"{name}: {len(frame)} dòng")
    with pd.ExcelWriter(os.path.join(DATAOFANH, "EV_A02_SURVEY_RAW.xlsx")) as writer:
        survey_stations.to_excel(writer, sheet_name="Tram", index=False)
        survey_ports.to_excel(writer, sheet_name="Cong_sac", index=False)
    with pd.ExcelWriter(os.path.join(DATAOFANH, "EV_A02_DEMO_SEED.xlsx")) as writer:
        demo_stations.to_excel(writer, sheet_name="Tram_demo", index=False)
        overrides.to_excel(writer, sheet_name="Tram_ghi_de", index=False)
        demo_ports.to_excel(writer, sheet_name="Cong_demo", index=False)


if __name__ == "__main__":
    main()
