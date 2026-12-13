# scripts/demo_seed.py
"""DEMO_SEED: dữ liệu giả lập cho demo, tách khỏi dữ liệu khảo sát (SURVEY_RAW).

Quy tắc nhãn (sheet A02 QA, docs/audit/BACKLOG_REVIEW.md EV-A02):
- Dữ liệu khảo sát giữ nguyên trạng thái/verified của nó; seed này KHÔNG đổi dòng khảo sát.
- Mọi trạm ở đây là giả định: `source_type='SIMULATED'`, `source_ref` trỏ về file này, tên
  có hậu tố "(Mô phỏng)" và `qa_notes` ghi rõ giá trị nào là giả định.

Seed chỉ thêm dòng còn thiếu (khóa tự nhiên: email HOST, `ocpp_id` trạm, `port_code` trong
trạm, biển số xe), không ghi đè: ADMIN duyệt/khóa trạm demo vẫn giữ sau mỗi lần
`docker compose up` chạy lại catalog-seed.

Trạm giờ hành chính 06:00–22:00 được duyệt sẵn (ACTIVE/verified): snapshot tối ưu gửi
mọi khung giờ mở cửa trong horizon (`backend/ai_contract.py::_station_intervals`, EV-N01).
"""

SOURCE_REF = "DEMO_SEED scripts/demo_seed.py – dữ liệu mô phỏng, không phải khảo sát"

DEMO_HOSTS = (
    ("host2@sharegrid.vn", "Lê Văn Chủ Trạm 2 (Mô phỏng)", "0901000012"),
    ("host3@sharegrid.vn", "Phạm Thị Chủ Trạm 3 (Mô phỏng)", "0901000013"),
    # EV-A02: chủ trạm demo thứ tư, nhận trạm Đợt 1 cụm 2 và bãi chung cư mẫu (data/catalog).
    ("host4@sharegrid.vn", "Hoàng Văn Chủ Trạm 4 (Mô phỏng)", "0901000014"),
)

# Cổng (port_code, connector_type, control_type, min_kw, max_kw).
# Cổng AC_HOME xe máy là ổ cắm bật/tắt 1,0 kW: bằng max_kw của mẫu xe máy trong
# vehicle_model, nên solver bật được (ON_OFF cần công suất cổng <= công suất xe).
_AC_HOME_1KW = ("AC_HOME", "ON_OFF_SWITCH", 1.0, 1.0)

DEMO_STATIONS = (
    {
        "ocpp_id": "DEMO_SIM_0001",
        "host_email": "host2@sharegrid.vn",
        "cluster_id": 1,
        "name": "ShareGrid Bạch Đằng – xe máy (Mô phỏng)",
        "address": "Đường Bạch Đằng, Hải Châu, Đà Nẵng",
        "province": "Đà Nẵng",
        "supported_vehicle_type": "MOTORBIKE",
        "status": "ACTIVE",
        "lat": 16.071200,
        "lng": 108.224500,
        "open_time": "00:00",
        "close_time": "23:59",
        "is_24h": True,
        "station_power_kw": 4.0,
        "service_fee_vnd": 3000,
        "ports": tuple((f"P{i}", *_AC_HOME_1KW) for i in range(1, 5)),
    },
    {
        "ocpp_id": "DEMO_SIM_0002",
        "host_email": "host3@sharegrid.vn",
        "cluster_id": 2,
        "name": "ShareGrid Sơn Trà – ô tô & xe máy (Mô phỏng)",
        "address": "Đường Võ Nguyên Giáp, Sơn Trà, Đà Nẵng",
        "province": "Đà Nẵng",
        "supported_vehicle_type": "ALL",
        "status": "ACTIVE",
        "lat": 16.079000,
        "lng": 108.244000,
        "open_time": "00:00",
        "close_time": "23:59",
        "is_24h": True,
        "station_power_kw": 30.0,
        "service_fee_vnd": 5000,
        "ports": (
            ("P1", "CCS2", "CONTINUOUS", 2.0, 22.0),
            ("P2", "Type2", "CONTINUOUS", 1.4, 11.0),
            ("P3", *_AC_HOME_1KW),
            ("P4", *_AC_HOME_1KW),
        ),
    },
    {
        "ocpp_id": "DEMO_SIM_0003",
        "host_email": "host2@sharegrid.vn",
        "cluster_id": 3,
        "name": "ShareGrid Cầu Giấy (Mô phỏng)",
        "address": "Đường Trần Duy Hưng, Cầu Giấy, Hà Nội",
        "province": "Hà Nội",
        "supported_vehicle_type": "ALL",
        "status": "ACTIVE",
        "lat": 21.036200,
        "lng": 105.790500,
        "open_time": "00:00",
        "close_time": "23:59",
        "is_24h": True,
        "station_power_kw": 60.0,
        "service_fee_vnd": 5000,
        "ports": (
            ("P1", "CCS2", "CONTINUOUS", 2.0, 60.0),
            ("P2", "Type2", "CONTINUOUS", 1.4, 11.0),
            ("P3", *_AC_HOME_1KW),
        ),
    },
    {
        "ocpp_id": "DEMO_SIM_0004",
        "host_email": "host3@sharegrid.vn",
        "cluster_id": 4,
        "name": "ShareGrid Quận 1 (Mô phỏng)",
        "address": "Đường Nguyễn Huệ, Quận 1, TP. Hồ Chí Minh",
        "province": "TP. Hồ Chí Minh",
        "supported_vehicle_type": "ALL",
        "status": "ACTIVE",
        "lat": 10.775600,
        "lng": 106.701900,
        "open_time": "00:00",
        "close_time": "23:59",
        "is_24h": True,
        "station_power_kw": 60.0,
        "service_fee_vnd": 5000,
        "ports": (
            ("P1", "CCS2", "CONTINUOUS", 2.0, 60.0),
            ("P2", "Type2", "CONTINUOUS", 1.4, 11.0),
            ("P3", *_AC_HOME_1KW),
        ),
    },
    {
        "ocpp_id": "DEMO_SIM_0005",
        "host_email": "host2@sharegrid.vn",
        "cluster_id": 1,
        "name": "ShareGrid Hải Châu – giờ hành chính (Mô phỏng)",
        "address": "Đường Nguyễn Văn Linh, Hải Châu, Đà Nẵng",
        "province": "Đà Nẵng",
        "supported_vehicle_type": "CAR",
        "status": "ACTIVE",
        "lat": 16.054400,
        "lng": 108.202200,
        "open_time": "06:00",
        "close_time": "22:00",
        "is_24h": False,
        "station_power_kw": 22.0,
        "service_fee_vnd": 5000,
        "ports": (
            ("P1", "Type2", "CONTINUOUS", 1.4, 11.0),
            ("P2", "Type2", "CONTINUOUS", 1.4, 11.0),
        ),
    },
    {
        "ocpp_id": "DEMO_SIM_0006",
        "host_email": "host3@sharegrid.vn",
        "cluster_id": 2,
        "name": "ShareGrid Ngũ Hành Sơn – giờ hành chính (Mô phỏng)",
        "address": "Đường Lê Văn Hiến, Ngũ Hành Sơn, Đà Nẵng",
        "province": "Đà Nẵng",
        "supported_vehicle_type": "ALL",
        "status": "ACTIVE",
        "lat": 16.033000,
        "lng": 108.246000,
        "open_time": "06:00",
        "close_time": "22:00",
        "is_24h": False,
        "station_power_kw": 22.0,
        "service_fee_vnd": 5000,
        "ports": (
            ("P1", "CCS2", "CONTINUOUS", 2.0, 22.0),
            ("P2", *_AC_HOME_1KW),
        ),
    },
)

# Xe máy demo cho USER demo: mẫu lấy từ vehicle_model (không tự nhập thông số hãng).
DEMO_MOTORBIKE = {
    "brand": "VinFast",
    "model_name": "Feliz S (LFP)",
    "plate_number": "43-B1 999.01",  # dạng chuẩn xe máy (backend/plates.py)
    "nickname": "Feliz S (Mô phỏng)",
}


def _qa_notes(station):
    hours = (
        "24h" if station["is_24h"]
        else f"{station['open_time']}–{station['close_time']}"
    )
    approval = (
        "ACTIVE/verified đặt sẵn cho demo"
        if station["status"] == "ACTIVE"
        else "PENDING chờ ADMIN duyệt"
    )
    return (
        "Dữ liệu mô phỏng (DEMO_SEED), không phải khảo sát. Giả định: tọa độ, giờ mở cửa "
        f"{hours}, station_power_kw={station['station_power_kw']}, cấu hình cổng, phí dịch vụ; "
        f"{approval}."
    )


def _ensure_hosts(cursor):
    host_ids = {}
    for email, full_name, phone in DEMO_HOSTS:
        cursor.execute(
            """
            INSERT INTO app_user (role, full_name, email, phone, status)
            SELECT 'HOST', %s, %s, %s, 'ACTIVE'
            WHERE NOT EXISTS (SELECT 1 FROM app_user WHERE lower(email) = %s)
            """,
            (full_name, email, phone, email),
        )
        cursor.execute(
            "SELECT user_id, role FROM app_user WHERE lower(email) = %s", (email,)
        )
        user_id, role = cursor.fetchone()
        if role == "HOST":
            host_ids[email] = user_id
    return host_ids


def _ensure_station(cursor, station, owner_id):
    cursor.execute(
        "SELECT station_id FROM charging_station WHERE source_type = 'SIMULATED' AND ocpp_id = %s",
        (station["ocpp_id"],),
    )
    row = cursor.fetchone()
    if row is not None:
        return row[0]
    active = station["status"] == "ACTIVE"
    cursor.execute(
        """
        INSERT INTO charging_station (
            cluster_id, owner_id, name, address, province, area_label,
            supported_vehicle_type, status, ocpp_id, source_type, source_ref,
            lat, lng, location, open_time, close_time, is_24h, verified,
            station_power_kw, service_fee_vnd, max_session_minutes, listed_network, qa_notes
        ) VALUES (
            %s, %s, %s, %s, %s, 'Demo mô phỏng',
            %s, %s, %s, 'SIMULATED', %s,
            %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326), %s, %s, %s, %s,
            %s, %s, 360, 'ShareGrid (mô phỏng)', %s
        )
        RETURNING station_id
        """,
        (
            station["cluster_id"], owner_id, station["name"], station["address"],
            station["province"], station["supported_vehicle_type"], station["status"],
            station["ocpp_id"], SOURCE_REF,
            station["lat"], station["lng"], station["lng"], station["lat"],
            station["open_time"], station["close_time"], station["is_24h"], active,
            station["station_power_kw"], station["service_fee_vnd"], _qa_notes(station),
        ),
    )
    return cursor.fetchone()[0]


def _ensure_ports(cursor, station_id, station):
    port_status = "ACTIVE" if station["status"] == "ACTIVE" else "MAINTENANCE"
    for port_code, connector, control, min_kw, max_kw in station["ports"]:
        cursor.execute(
            """
            INSERT INTO port (station_id, port_code, connector_type, control_type,
                              status, min_power_kw, max_power_kw)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT ON CONSTRAINT uk_station_port_code DO NOTHING
            """,
            (station_id, port_code, connector, control, port_status, min_kw, max_kw),
        )


def _ensure_demo_motorbike(cursor, user_id):
    cursor.execute(
        "SELECT model_id FROM vehicle_model WHERE brand = %s AND model_name = %s "
        "AND vehicle_type = 'MOTORBIKE' AND connector_type = 'AC_HOME' ORDER BY model_id LIMIT 1",
        (DEMO_MOTORBIKE["brand"], DEMO_MOTORBIKE["model_name"]),
    )
    model = cursor.fetchone()
    if model is None:
        return
    cursor.execute(
        """
        INSERT INTO vehicle (user_id, model_id, plate_number, nickname, default_soc_target, is_default)
        SELECT %s, %s, %s, %s, 80.00, FALSE
        WHERE NOT EXISTS (
            SELECT 1 FROM vehicle WHERE plate_number = %s AND archived_at IS NULL
        )
        """,
        (user_id, model[0], DEMO_MOTORBIKE["plate_number"], DEMO_MOTORBIKE["nickname"],
         DEMO_MOTORBIKE["plate_number"]),
    )


def seed_demo_catalog(cursor, demo_user_id=None):
    """Thêm HOST, trạm, cổng và xe máy demo còn thiếu. Gọi sau khi đã có cụm và vehicle_model."""
    host_ids = _ensure_hosts(cursor)
    for station in DEMO_STATIONS:
        owner_id = host_ids.get(station["host_email"])
        if owner_id is None:
            print(f"Bỏ qua trạm demo {station['ocpp_id']}: {station['host_email']} không phải HOST.")
            continue
        station_id = _ensure_station(cursor, station, owner_id)
        _ensure_ports(cursor, station_id, station)
    if demo_user_id is not None:
        _ensure_demo_motorbike(cursor, demo_user_id)
