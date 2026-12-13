-- Ticket 16 (EV-T11): cột cam kết năng lượng khi người dùng xác nhận lịch.
-- Ngữ nghĩa theo EV-N06 (003_booking_guarantee.sql, backend/commitment.py): committed_kwh =
-- kWh lưới lịch hiện hành cấp được cho cả phiên, commit_until = departure_time. NULL khi chưa
-- xác nhận. AI trả commitment_met; lượt tối ưu phá cam kết sinh notification khẩn
-- COMMITMENT_BROKEN.
-- Đồng bộ với schema_19_tables.sql; chạy lại được trên DB mới đã có thay đổi.

ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS committed_kwh NUMERIC(14,6);
ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS commit_until TIMESTAMPTZ;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'chk_request_commitment'
    ) THEN
        ALTER TABLE charging_request ADD CONSTRAINT chk_request_commitment CHECK (
            (committed_kwh IS NULL AND commit_until IS NULL)
            OR (committed_kwh >= 0 AND commit_until IS NOT NULL)
        );
    END IF;
END $$;
