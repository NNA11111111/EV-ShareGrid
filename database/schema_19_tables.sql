-- Kích hoạt tiện ích mở rộng PostGIS
CREATE EXTENSION IF NOT EXISTS postgis;

-- 1. app_user
CREATE TABLE app_user (
    user_id BIGSERIAL PRIMARY KEY,
    role VARCHAR(20) NOT NULL CHECK (role IN ('USER', 'HOST', 'ADMIN')),
    full_name VARCHAR(100) NOT NULL,
    email VARCHAR(100) UNIQUE NOT NULL,
    phone VARCHAR(20),
    google_id VARCHAR(100),
    password_hash TEXT,
    password_changed_at TIMESTAMPTZ,
    reliability_score NUMERIC(5,2) DEFAULT 95.00,
    status VARCHAR(20) DEFAULT 'ACTIVE',
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

-- 2. vehicle_model
CREATE TABLE vehicle_model (
    model_id BIGSERIAL PRIMARY KEY,
    brand VARCHAR(50) NOT NULL,
    model_name VARCHAR(50) NOT NULL,
    vehicle_type VARCHAR(20) CHECK (vehicle_type IN ('CAR', 'MOTORBIKE')),
    connector_type VARCHAR(50) CHECK (connector_type IN ('CCS2', 'Type2', 'AC_HOME', 'CHAdeMO')),
    source_type VARCHAR(20) DEFAULT 'REAL',
    source_ref TEXT,
    battery_kwh NUMERIC(10,3) NOT NULL,
    max_kw NUMERIC(10,3) NOT NULL,
    max_ac_kw NUMERIC(10,3),
    max_dc_kw NUMERIC(10,3),
    standard_charger_kw NUMERIC(10,3),
    data_note TEXT
);

-- 3. vehicle
CREATE TABLE vehicle (
    vehicle_id BIGSERIAL PRIMARY KEY,
    user_id BIGINT REFERENCES app_user(user_id) ON DELETE CASCADE,
    model_id BIGINT REFERENCES vehicle_model(model_id),
    plate_number VARCHAR(20) NOT NULL,
    nickname VARCHAR(50),
    default_soc_target NUMERIC(5,2) DEFAULT 80.00,
    is_default BOOLEAN DEFAULT FALSE,
    -- Xóa xe = lưu trữ (giữ lịch sử charging_request); NULL = đang dùng.
    archived_at TIMESTAMPTZ
);
-- Biển số duy nhất trong số xe chưa lưu trữ (xe đã bán/xóa có thể được đăng ký lại).
CREATE UNIQUE INDEX uq_vehicle_plate_active ON vehicle (plate_number) WHERE archived_at IS NULL;
-- Mỗi người dùng tối đa một xe mặc định trong số xe chưa lưu trữ.
CREATE UNIQUE INDEX uq_vehicle_default_per_user ON vehicle (user_id) WHERE is_default AND archived_at IS NULL;

-- 4. grid_cluster
CREATE TABLE grid_cluster (
    cluster_id BIGSERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    province VARCHAR(50) NOT NULL,
    timezone VARCHAR(50) DEFAULT 'Asia/Ho_Chi_Minh',
    status VARCHAR(20) DEFAULT 'ACTIVE',
    h3_index VARCHAR(20),
    centroid_lat NUMERIC(9,6),
    centroid_lng NUMERIC(9,6),
    boundary GEOMETRY(MultiPolygon, 4326),
    grid_limit_kw NUMERIC(12,3) NOT NULL
        CONSTRAINT chk_cluster_grid_limit_positive CHECK (grid_limit_kw > 0),
    -- Trần cụm là cấu hình dự án (migration 340), không phải tải lưới đo được.
    grid_limit_source VARCHAR(20) NOT NULL DEFAULT 'CONFIG'
        CONSTRAINT grid_cluster_grid_limit_source_check CHECK (grid_limit_source IN ('CONFIG', 'REAL')),
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    -- Tăng ở mọi event đổi input của cụm (backend.jobs.enqueue_optimization); xem migration 331.
    input_seq BIGINT NOT NULL DEFAULT 0
);

-- 5. charging_station
CREATE TABLE charging_station (
    station_id BIGSERIAL PRIMARY KEY,
    cluster_id BIGINT REFERENCES grid_cluster(cluster_id),
    owner_id BIGINT REFERENCES app_user(user_id),
    name VARCHAR(100) NOT NULL,
    address TEXT NOT NULL,
    province VARCHAR(50) NOT NULL,
    area_label VARCHAR(50),
    supported_vehicle_type VARCHAR(20) DEFAULT 'ALL',
    -- REJECTED: ADMIN từ chối (HOST sửa để gửi duyệt lại); LOCKED: ADMIN khóa (migration 170).
    status VARCHAR(20) DEFAULT 'PENDING'
        CONSTRAINT charging_station_status_check
        CHECK (status IN ('PENDING', 'ACTIVE', 'MAINTENANCE', 'OFFLINE', 'REJECTED', 'LOCKED')),
    ocpp_id VARCHAR(50),
    phone VARCHAR(20),
    osm_id VARCHAR(50),
    source_type VARCHAR(20) DEFAULT 'SURVEY',
    source_ref TEXT,
    lat NUMERIC(9,6),
    lng NUMERIC(9,6),
    location GEOMETRY(Point, 4326),
    open_time TIME DEFAULT '00:00',
    close_time TIME DEFAULT '23:59',
    is_24h BOOLEAN DEFAULT TRUE,
    verified BOOLEAN DEFAULT FALSE,
    station_power_kw NUMERIC(12,3) NOT NULL
        CONSTRAINT chk_station_power_non_negative CHECK (station_power_kw >= 0),
    service_fee_vnd NUMERIC(14,2) DEFAULT 0.00,
    price_override_vnd_kwh NUMERIC(14,2),
    max_session_minutes INTEGER DEFAULT 360,
    rating NUMERIC(3,2),
    listed_network VARCHAR(50),
    listed_port_count INTEGER,
    listed_max_port_kw NUMERIC(10,3),
    qa_notes TEXT,
    -- Nhãn nguồn từng trường (migration 340): TAI_CHO/NHA_VAN_HANH, NIEM_YET, ASSUMED, SIMULATED, CONFIG, KHONG_RO.
    field_sources JSONB NOT NULL DEFAULT '{}'::jsonb
        CONSTRAINT charging_station_field_sources_check CHECK (
            jsonb_typeof(field_sources) = 'object'
            AND NOT jsonb_path_exists(
                field_sources,
                '$.* ? (@ != "TAI_CHO" && @ != "NHA_VAN_HANH" && @ != "NIEM_YET" && @ != "ASSUMED"
                        && @ != "SIMULATED" && @ != "CONFIG" && @ != "KHONG_RO")'
            )
        ),
    -- Thời điểm HOST dự kiến cả trạm hoạt động lại (chỉ khi MAINTENANCE/OFFLINE).
    expected_back_at TIMESTAMPTZ,
    CONSTRAINT ck_station_expected_back_at_inactive
        CHECK (status IN ('MAINTENANCE', 'OFFLINE') OR expected_back_at IS NULL)
);
CREATE INDEX idx_charging_station_location ON charging_station USING GIST(location);

-- 6. port
CREATE TABLE port (
    port_id BIGSERIAL PRIMARY KEY,
    station_id BIGINT REFERENCES charging_station(station_id) ON DELETE CASCADE,
    port_code VARCHAR(20) NOT NULL,
    connector_type VARCHAR(20) NOT NULL
        CONSTRAINT chk_port_connector_type CHECK (connector_type IN ('CCS2', 'Type2', 'CHAdeMO', 'AC_HOME')),
    control_type VARCHAR(20) CHECK (control_type IN ('CONTINUOUS', 'ON_OFF_SWITCH')),
    status VARCHAR(20) DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'MAINTENANCE', 'OFFLINE')),
    min_power_kw NUMERIC(10,3) DEFAULT 0.000,
    max_power_kw NUMERIC(10,3) NOT NULL,
    -- Nguồn cấu hình cổng (migration 340).
    source_type VARCHAR(20) NOT NULL DEFAULT 'SURVEY'
        CONSTRAINT port_source_type_check CHECK (source_type IN ('REAL', 'SURVEY', 'SIMULATED')),
    -- Thời điểm HOST dự kiến cổng hoạt động lại (chỉ khi MAINTENANCE/OFFLINE).
    expected_back_at TIMESTAMPTZ,
    CONSTRAINT uk_station_port_code UNIQUE (station_id, port_code),
    CONSTRAINT ck_port_expected_back_at_inactive
        CHECK (status <> 'ACTIVE' OR expected_back_at IS NULL),
    CONSTRAINT chk_port_power_range
        CHECK (min_power_kw >= 0 AND max_power_kw > 0 AND min_power_kw <= max_power_kw)
);

-- 7. tariff_window
CREATE TABLE tariff_window (
    tariff_id BIGSERIAL PRIMARY KEY,
    cluster_id BIGINT REFERENCES grid_cluster(cluster_id),
    day_type VARCHAR(20) CONSTRAINT tariff_window_day_type_check
        CHECK (day_type IN ('WEEKDAY', 'WEEKEND', 'HOLIDAY', 'MON_SAT', 'SUNDAY')),
    band VARCHAR(20) CHECK (band IN ('OFF_PEAK', 'NORMAL', 'PEAK')),
    source_ref VARCHAR(100),
    start_time TIME NOT NULL,
    end_time TIME NOT NULL,
    price_vnd_kwh NUMERIC(14,2) NOT NULL,
    valid_from DATE DEFAULT CURRENT_DATE,
    valid_to DATE DEFAULT '2099-12-31'
);

-- 8. simulation_scenario
CREATE TABLE simulation_scenario (
    scenario_id BIGSERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    source_type VARCHAR(20) DEFAULT 'SIMULATED',
    seed INT DEFAULT 42,
    registry_users INT DEFAULT 100000,
    active_requests INT NOT NULL,
    config_json JSONB,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);

-- 9. optimization_job
CREATE TABLE optimization_job (
    job_id BIGSERIAL PRIMARY KEY,
    cluster_id BIGINT REFERENCES grid_cluster(cluster_id),
    target_version BIGINT NOT NULL,
    status VARCHAR(20) DEFAULT 'QUEUED' CONSTRAINT optimization_job_status_check
        CHECK (status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED', 'SUPERSEDED')),
    events_count INT DEFAULT 1,
    attempt_count INT DEFAULT 0,
    queued_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    lease_expires_at TIMESTAMPTZ,
    worker_id VARCHAR(50),
    -- Hàng đợi (ticket 10, migration 100): nguyên nhân gần nhất, request/event đã gộp,
    -- token fencing của lần claim, lỗi cuối, job kế tiếp khi job này bị thay.
    trigger_type VARCHAR(50),
    request_ids BIGINT[] NOT NULL DEFAULT '{}',
    event_ids BIGINT[] NOT NULL DEFAULT '{}',
    lease_token VARCHAR(64),
    error_code VARCHAR(50),
    error_message TEXT,
    superseded_by_job_id BIGINT REFERENCES optimization_job(job_id)
);

-- 10. charging_request
CREATE TABLE charging_request (
    request_id BIGSERIAL PRIMARY KEY,
    user_id BIGINT REFERENCES app_user(user_id),
    vehicle_id BIGINT REFERENCES vehicle(vehicle_id),
    cluster_id BIGINT REFERENCES grid_cluster(cluster_id),
    station_id BIGINT REFERENCES charging_station(station_id),
    scenario_id BIGINT REFERENCES simulation_scenario(scenario_id),
    -- Idempotency theo từng người dùng (UNIQUE (user_id, idempotency_key) bên dưới);
    -- request_hash = SHA-256 hex của payload đã chuẩn hóa (migration 090).
    idempotency_key VARCHAR(100),
    request_hash CHAR(64),
    arrival_time TIMESTAMPTZ NOT NULL,
    departure_time TIMESTAMPTZ NOT NULL,
    soc_now NUMERIC(5,2) NOT NULL,
    soc_target NUMERIC(5,2) NOT NULL,
    battery_kwh_snapshot NUMERIC(10,3) NOT NULL,
    max_kw_snapshot NUMERIC(10,3) NOT NULL,
    eta NUMERIC(4,3) DEFAULT 0.90,
    energy_needed_kwh NUMERIC(14,6) NOT NULL,
    shortfall_kwh NUMERIC(14,6) DEFAULT 0.0,
    priority_weight NUMERIC(8,3) DEFAULT 1.0,
    status VARCHAR(20) DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SCHEDULED', 'CONFIRMED', 'CHARGING', 'DONE', 'CANCELLED', 'NO_SHOW', 'FAILED')),
    -- Cam kết khi xác nhận (EV-N06, migration 003/160): kWh lưới lịch hiện hành cấp được cho
    -- cả phiên (gồm phần đã nạp), hiệu lực tới commit_until = departure_time. NULL khi chưa
    -- xác nhận; trigger trg_clear_commitment_on_edit xóa khi sửa giờ/SOC.
    committed_kwh NUMERIC(14,6),
    commit_until TIMESTAMPTZ,
    -- Tùy chọn "Làm tròn theo giờ" (EV-N06): khối sạc bắt đầu lúc :00, dài bội số 1 giờ.
    hourly_rounding BOOLEAN NOT NULL DEFAULT FALSE,
    -- Walk-in và hàng chờ ảo theo trạm (migration 190): WAITING → HELD (giữ held_port_id tới
    -- hold_expires_at) → SEATED khi check-in, hoặc EXPIRED khi hết giờ giữ.
    is_walk_in BOOLEAN NOT NULL DEFAULT FALSE,
    walkin_status VARCHAR(10),
    walkin_queued_at TIMESTAMPTZ,
    held_port_id BIGINT REFERENCES port(port_id),
    hold_expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_request_soc CHECK (soc_now < soc_target AND soc_target <= 100),
    CONSTRAINT chk_request_time CHECK (departure_time > arrival_time),
    CONSTRAINT chk_request_commitment CHECK (
        (committed_kwh IS NULL AND commit_until IS NULL)
        OR (committed_kwh >= 0 AND commit_until IS NOT NULL)
    ),
    CONSTRAINT chk_request_commit CHECK (committed_kwh IS NULL OR (committed_kwh >= 0 AND committed_kwh <= energy_needed_kwh)),
    CONSTRAINT chk_request_walkin CHECK (
        (NOT is_walk_in AND walkin_status IS NULL AND walkin_queued_at IS NULL
            AND held_port_id IS NULL AND hold_expires_at IS NULL)
        OR (is_walk_in AND walkin_queued_at IS NOT NULL AND walkin_status IN ('WAITING', 'HELD', 'SEATED', 'EXPIRED')
            AND (walkin_status <> 'HELD' OR (held_port_id IS NOT NULL AND hold_expires_at IS NOT NULL)))
    )
);

-- Cam kết hết hiệu lực khi người dùng sửa giờ hoặc SOC (EV-N06).
CREATE OR REPLACE FUNCTION clear_commitment_on_edit() RETURNS trigger AS $$
BEGIN
    NEW.committed_kwh := NULL;
    NEW.commit_until := NULL;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_clear_commitment_on_edit
    BEFORE UPDATE OF arrival_time, departure_time, soc_now, soc_target ON charging_request
    FOR EACH ROW
    WHEN (OLD.arrival_time IS DISTINCT FROM NEW.arrival_time
          OR OLD.departure_time IS DISTINCT FROM NEW.departure_time
          OR OLD.soc_now IS DISTINCT FROM NEW.soc_now
          OR OLD.soc_target IS DISTINCT FROM NEW.soc_target)
    EXECUTE FUNCTION clear_commitment_on_edit();

-- 11. optimization_run
CREATE TABLE optimization_run (
    run_id BIGSERIAL PRIMARY KEY,
    cluster_id BIGINT REFERENCES grid_cluster(cluster_id),
    scenario_id BIGINT REFERENCES simulation_scenario(scenario_id),
    job_id BIGINT REFERENCES optimization_job(job_id),
    algorithm VARCHAR(50) NOT NULL,
    trigger_type VARCHAR(50) DEFAULT 'NEW_BOOKING',
    status VARCHAR(20) CHECK (status IN ('OPTIMAL', 'FEASIBLE', 'FALLBACK', 'INFEASIBLE', 'ERROR')),
    code_version VARCHAR(50) DEFAULT 'v1.0.0',
    started_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    solve_ms INT NOT NULL,
    seed INT DEFAULT 42,
    slot_minutes INT DEFAULT 15,
    n_requests INT NOT NULL,
    weights_json JSONB,
    input_json JSONB,
    kpi_json JSONB,
    -- FallbackReason AI trả (NULL khi NONE); xem migration 330.
    fallback_reason VARCHAR(30)
);

-- 12. run_request
CREATE TABLE run_request (
    run_id BIGINT REFERENCES optimization_run(run_id) ON DELETE CASCADE,
    request_id BIGINT REFERENCES charging_request(request_id) ON DELETE CASCADE,
    allocated_kwh NUMERIC(14,6) NOT NULL,
    shortfall_kwh NUMERIC(14,6) DEFAULT 0.0,
    expected_soc NUMERIC(5,2) NOT NULL,
    estimated_cost_vnd NUMERIC(14,2) NOT NULL,
    explanation TEXT,
    PRIMARY KEY (run_id, request_id)
);

-- 13. schedule
CREATE TABLE schedule (
    schedule_id BIGSERIAL PRIMARY KEY,
    run_id BIGINT REFERENCES optimization_run(run_id),
    request_id BIGINT REFERENCES charging_request(request_id),
    port_id BIGINT REFERENCES port(port_id),
    slot_start TIMESTAMPTZ NOT NULL
        CONSTRAINT chk_schedule_slot_aligned CHECK (mod(extract(epoch FROM slot_start), 900) = 0),
    power_kw NUMERIC(10,6) NOT NULL CONSTRAINT chk_schedule_power_positive CHECK (power_kw > 0),
    version INT DEFAULT 1,
    is_active BOOLEAN DEFAULT TRUE,
    -- Đơn giá chốt khi commit (ticket 08); NULL = dòng cũ, tính theo biểu giá hiện hành.
    unit_price_vnd NUMERIC(14,2) CONSTRAINT chk_schedule_unit_price_non_negative
        CHECK (unit_price_vnd IS NULL OR unit_price_vnd >= 0)
);
CREATE UNIQUE INDEX idx_schedule_active_port_slot ON schedule (port_id, slot_start) WHERE (is_active = TRUE);

-- 14. charging_session
CREATE TABLE charging_session (
    session_id BIGSERIAL PRIMARY KEY,
    request_id BIGINT REFERENCES charging_request(request_id),
    port_id BIGINT REFERENCES port(port_id),
    start_time TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    end_time TIMESTAMPTZ,
    energy_kwh NUMERIC(14,6) DEFAULT 0.0,
    soc_start NUMERIC(5,2),
    soc_end NUMERIC(5,2),
    cost_energy_vnd NUMERIC(14,2) DEFAULT 0.0,
    cost_service_vnd NUMERIC(14,2) DEFAULT 0.0,
    total_vnd NUMERIC(14,2) DEFAULT 0.0,
    stop_reason VARCHAR(50),
    status VARCHAR(20) DEFAULT 'IN_PROGRESS',
    is_simulated BOOLEAN DEFAULT TRUE
);

-- 15. notification
CREATE TABLE notification (
    notif_id BIGSERIAL PRIMARY KEY,
    user_id BIGINT REFERENCES app_user(user_id),
    request_id BIGINT REFERENCES charging_request(request_id),
    type VARCHAR(50) NOT NULL,
    title VARCHAR(200) NOT NULL,
    body TEXT NOT NULL,
    channel VARCHAR(20) DEFAULT 'APP_PUSH',
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    sent_at TIMESTAMPTZ,
    read_at TIMESTAMPTZ,
    -- Dữ liệu có cấu trúc (migration 150): diff của SCHEDULE_CHANGED (version, cổng/giờ cũ → mới, lý do).
    payload_json JSONB
);

-- Thông báo mới → pg_notify cho SSE /api/v1/notifications/stream (migration 191).
CREATE OR REPLACE FUNCTION notify_notification_insert() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify(
        'evsg_notification',
        json_build_object('user_id', NEW.user_id, 'notif_id', NEW.notif_id)::text
    );
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER trg_notification_notify
    AFTER INSERT ON notification
    FOR EACH ROW EXECUTE FUNCTION notify_notification_insert();

-- 16. forecast_model
CREATE TABLE forecast_model (
    model_id BIGSERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    version VARCHAR(20) NOT NULL,
    algorithm VARCHAR(50) NOT NULL,
    artifact_path TEXT,
    status VARCHAR(20) DEFAULT 'ACTIVE',
    trained_until TIMESTAMPTZ,
    metrics_json JSONB
);

-- 17. demand_forecast
CREATE TABLE demand_forecast (
    forecast_id BIGSERIAL PRIMARY KEY,
    cluster_id BIGINT REFERENCES grid_cluster(cluster_id),
    model_id BIGINT REFERENCES forecast_model(model_id),
    generated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    hour_start TIMESTAMPTZ NOT NULL,
    pred_arrivals NUMERIC(12,3) NOT NULL
);

-- 18. benchmark_result
CREATE TABLE benchmark_result (
    benchmark_id BIGSERIAL PRIMARY KEY,
    scenario_id BIGINT REFERENCES simulation_scenario(scenario_id),
    run_id BIGINT REFERENCES optimization_run(run_id),
    algorithm VARCHAR(50) NOT NULL,
    repeat_no INT DEFAULT 1,
    metrics_json JSONB NOT NULL,
    measured_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_scenario_algo_repeat UNIQUE (scenario_id, algorithm, repeat_no)
);

-- 19. outbox_event
CREATE TABLE outbox_event (
    event_id BIGSERIAL PRIMARY KEY,
    cluster_id BIGINT REFERENCES grid_cluster(cluster_id),
    aggregate_type VARCHAR(50) NOT NULL,
    aggregate_id BIGINT NOT NULL,
    event_type VARCHAR(50) NOT NULL,
    payload_json JSONB NOT NULL,
    dedupe_key VARCHAR(100) UNIQUE,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    published_at TIMESTAMPTZ,
    attempts INT DEFAULT 0,
    -- PENDING / PUBLISHED / FAILED (thử lại lúc next_attempt_at) / DEAD (migration 100).
    status VARCHAR(20) DEFAULT 'PENDING',
    next_attempt_at TIMESTAMPTZ,
    last_error TEXT
);

-- 20. audit_log (ticket 17, D-09): thao tác ADMIN/HOST làm đổi dữ liệu, cũ -> mới.
-- Không FK tới app_user: nhật ký sống lâu hơn tài khoản.
CREATE TABLE audit_log (
    audit_id BIGSERIAL PRIMARY KEY,
    actor_user_id BIGINT NOT NULL,
    actor_role VARCHAR(20) NOT NULL,
    actor_email VARCHAR(100),
    action VARCHAR(50) NOT NULL,
    entity_type VARCHAR(50) NOT NULL,
    entity_id BIGINT,
    old_value JSONB,
    new_value JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Index truy vấn nóng (EV-T09; migration 041_hot_indexes.sql cho volume cũ).
CREATE INDEX idx_charging_station_cluster_status ON charging_station (cluster_id, status);
CREATE INDEX idx_charging_request_cluster_status ON charging_request (cluster_id, status);
CREATE INDEX idx_charging_request_vehicle_arrival ON charging_request (vehicle_id, arrival_time);
CREATE INDEX idx_charging_request_user ON charging_request (user_id);
CREATE UNIQUE INDEX uq_charging_request_user_idempotency ON charging_request (user_id, idempotency_key);
CREATE INDEX idx_run_request_request ON run_request (request_id);
CREATE INDEX idx_schedule_request_slot ON schedule (request_id, slot_start);
CREATE INDEX idx_schedule_run ON schedule (run_id);
CREATE INDEX idx_charging_session_request ON charging_session (request_id);
CREATE INDEX idx_notification_user_created ON notification (user_id, created_at DESC);
CREATE UNIQUE INDEX uq_optimization_job_cluster_queued ON optimization_job (cluster_id) WHERE status = 'QUEUED';
CREATE INDEX idx_optimization_job_claim ON optimization_job (status, queued_at, job_id);
CREATE INDEX idx_optimization_job_request_ids ON optimization_job USING GIN (request_ids);
CREATE INDEX idx_outbox_event_retry ON outbox_event (status, next_attempt_at);
CREATE INDEX idx_request_walkin_queue ON charging_request (station_id, walkin_queued_at, request_id)
    WHERE walkin_status IN ('WAITING', 'HELD');
CREATE INDEX idx_audit_log_created ON audit_log (created_at DESC, audit_id DESC);
CREATE INDEX idx_audit_log_entity ON audit_log (entity_type, entity_id);
CREATE INDEX idx_audit_log_actor ON audit_log (actor_user_id, created_at DESC);
