-- NEW-T20: ràng buộc dữ liệu cho port và schedule (đồng bộ với schema_19_tables.sql).
-- Ràng buộc một xe mặc định/người ở 051 (cần cột vehicle.archived_at của 050).
-- Áp bằng runner: python -m backend.migrations (cả lượt chạy trong một transaction).
-- Chạy lại được trên DB mới đã có các ràng buộc này (DROP ... IF EXISTS rồi thêm lại).

-- 1. port.connector_type: chuẩn hóa alias cũ (cùng ánh xạ CONNECTOR_MAP trong
--    backend/ai_contract.py) rồi chỉ nhận bốn chuẩn đầu nối.
UPDATE port SET connector_type = 'CCS2' WHERE connector_type = 'CCS2_DC';
UPDATE port SET connector_type = 'AC_HOME' WHERE connector_type = 'AC_HOME_VINFAST_ADAPTER';
ALTER TABLE port DROP CONSTRAINT IF EXISTS chk_port_connector_type;
ALTER TABLE port ADD CONSTRAINT chk_port_connector_type
    CHECK (connector_type IN ('CCS2', 'Type2', 'CHAdeMO', 'AC_HOME'));

-- 2. port: 0 <= min_power_kw <= max_power_kw, max_power_kw > 0.
-- 3. schedule.power_kw > 0 (slot 0 kW không phải lịch sạc).
-- Volume cũ có dòng vi phạm không bị sửa âm thầm: ràng buộc thêm NOT VALID (vẫn chặn dòng
-- mới/sửa), chỉ VALIDATE khi dữ liệu hiện có đã sạch.
ALTER TABLE port DROP CONSTRAINT IF EXISTS chk_port_power_range;
ALTER TABLE port ADD CONSTRAINT chk_port_power_range
    CHECK (min_power_kw >= 0 AND max_power_kw > 0 AND min_power_kw <= max_power_kw) NOT VALID;

ALTER TABLE schedule DROP CONSTRAINT IF EXISTS chk_schedule_power_positive;
ALTER TABLE schedule ADD CONSTRAINT chk_schedule_power_positive CHECK (power_kw > 0) NOT VALID;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM port
        WHERE NOT (min_power_kw >= 0 AND max_power_kw > 0 AND min_power_kw <= max_power_kw)
    ) THEN
        ALTER TABLE port VALIDATE CONSTRAINT chk_port_power_range;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM schedule WHERE NOT (power_kw > 0)) THEN
        ALTER TABLE schedule VALIDATE CONSTRAINT chk_schedule_power_positive;
    END IF;
END $$;
