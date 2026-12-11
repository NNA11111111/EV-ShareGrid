-- 340_field_sources.sql – Nhãn nguồn cho từng thông số trạm/cổng và trần cụm (EV-A02, B2/B5).
-- Idempotent: runner backend/migrations.py chạy cả trên DB mới (schema_19_tables.sql đã có cột).
--
-- charging_station.field_sources: nhãn nguồn của từng trường, ví dụ
--   {"station_power_kw": "ASSUMED", "open_hours": "NIEM_YET", "ports": "SIMULATED"}.
--   Giá trị hợp lệ: TAI_CHO, NHA_VAN_HANH (xác nhận) · NIEM_YET (niêm yết) · ASSUMED (giả định)
--   · SIMULATED (mô phỏng) · CONFIG (cấu hình) · KHONG_RO (chưa rõ).
-- port.source_type: REAL (chủ trạm/nhà vận hành khai), SURVEY (khảo sát), SIMULATED (cấu hình demo).
-- grid_cluster.grid_limit_source: CONFIG = trần cụm do dự án cấu hình (EVN không công bố số này).


ALTER TABLE charging_station
    ADD COLUMN IF NOT EXISTS field_sources JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE port
    ADD COLUMN IF NOT EXISTS source_type VARCHAR(20) NOT NULL DEFAULT 'SURVEY';

ALTER TABLE grid_cluster
    ADD COLUMN IF NOT EXISTS grid_limit_source VARCHAR(20) NOT NULL DEFAULT 'CONFIG';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'charging_station_field_sources_check') THEN
        ALTER TABLE charging_station ADD CONSTRAINT charging_station_field_sources_check CHECK (
            jsonb_typeof(field_sources) = 'object'
            AND NOT jsonb_path_exists(
                field_sources,
                '$.* ? (@ != "TAI_CHO" && @ != "NHA_VAN_HANH" && @ != "NIEM_YET" && @ != "ASSUMED"
                        && @ != "SIMULATED" && @ != "CONFIG" && @ != "KHONG_RO")'
            )
        );
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'port_source_type_check') THEN
        ALTER TABLE port ADD CONSTRAINT port_source_type_check
            CHECK (source_type IN ('REAL', 'SURVEY', 'SIMULATED'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'grid_cluster_grid_limit_source_check') THEN
        ALTER TABLE grid_cluster ADD CONSTRAINT grid_cluster_grid_limit_source_check
            CHECK (grid_limit_source IN ('CONFIG', 'REAL'));
    END IF;
END $$;

COMMENT ON COLUMN charging_station.field_sources IS
    'Nhãn nguồn từng trường: TAI_CHO/NHA_VAN_HANH (xác nhận), NIEM_YET, ASSUMED, SIMULATED, CONFIG, KHONG_RO.';
COMMENT ON COLUMN port.source_type IS 'REAL (chủ trạm khai) / SURVEY (khảo sát) / SIMULATED (cấu hình demo).';
COMMENT ON COLUMN grid_cluster.grid_limit_kw IS 'Trần công suất cố định của cụm, do dự án cấu hình (không phải tải lưới đo được).';
COMMENT ON COLUMN grid_cluster.grid_limit_source IS 'CONFIG = cấu hình giả định của dự án; REAL = số liệu xác nhận với đơn vị điện lực.';


-- Backfill: trạm/cổng DEMO_SEED (source_type = SIMULATED, scripts/demo_seed.py) mang nhãn Mô phỏng.
UPDATE port AS p SET source_type = 'SIMULATED'
FROM charging_station AS s
WHERE s.station_id = p.station_id AND s.source_type = 'SIMULATED' AND p.source_type <> 'SIMULATED';

UPDATE charging_station SET field_sources = jsonb_build_object(
    'coordinates', 'SIMULATED', 'open_hours', 'SIMULATED', 'owner', 'SIMULATED', 'ports', 'SIMULATED',
    'service_fee_vnd', 'SIMULATED', 'station_power_kw', 'SIMULATED', 'status', 'SIMULATED', 'verified', 'SIMULATED')
WHERE source_type = 'SIMULATED' AND field_sources = '{}'::jsonb;
