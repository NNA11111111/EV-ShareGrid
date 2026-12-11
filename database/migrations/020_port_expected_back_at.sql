-- EV-T01b: HOST đặt cổng MAINTENANCE/OFFLINE kèm thời điểm dự kiến hoạt động lại.
-- Áp bằng runner: python -m backend.migrations (cả lượt chạy trong một transaction).
ALTER TABLE port ADD COLUMN IF NOT EXISTS expected_back_at TIMESTAMPTZ;

-- Dữ liệu cũ không có giá trị này nên constraint áp ngay được.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ck_port_expected_back_at_inactive'
          AND conrelid = 'port'::regclass
    ) THEN
        ALTER TABLE port ADD CONSTRAINT ck_port_expected_back_at_inactive
            CHECK (status <> 'ACTIVE' OR expected_back_at IS NULL);
    END IF;
END
$$;
