-- EV-N06: cam kết kWh khi người dùng xác nhận lịch và tùy chọn "Làm tròn theo giờ".
-- (Số 002 dành cho migration nhãn nguồn dữ liệu trạm theo kế hoạch dữ liệu.)
-- Chạy lại được nhiều lần trên cùng volume. Không viết BEGIN/COMMIT: backend/migrations.py
-- chạy cả lượt migration trong một transaction.
ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS committed_kwh NUMERIC(14,6);
ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS commit_until TIMESTAMPTZ;
ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS hourly_rounding BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE charging_request DROP CONSTRAINT IF EXISTS chk_request_commit;
ALTER TABLE charging_request ADD CONSTRAINT chk_request_commit
    CHECK (committed_kwh IS NULL OR (committed_kwh >= 0 AND committed_kwh <= energy_needed_kwh));

-- Cam kết hết hiệu lực khi người dùng sửa giờ hoặc SOC, dù sửa qua endpoint nào.
CREATE OR REPLACE FUNCTION clear_commitment_on_edit() RETURNS trigger AS $$
BEGIN
    NEW.committed_kwh := NULL;
    NEW.commit_until := NULL;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_clear_commitment_on_edit ON charging_request;
CREATE TRIGGER trg_clear_commitment_on_edit
    BEFORE UPDATE OF arrival_time, departure_time, soc_now, soc_target ON charging_request
    FOR EACH ROW
    WHEN (OLD.arrival_time IS DISTINCT FROM NEW.arrival_time
          OR OLD.departure_time IS DISTINCT FROM NEW.departure_time
          OR OLD.soc_now IS DISTINCT FROM NEW.soc_now
          OR OLD.soc_target IS DISTINCT FROM NEW.soc_target)
    EXECUTE FUNCTION clear_commitment_on_edit();
