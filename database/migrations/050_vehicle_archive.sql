-- Ticket 14 (NEW-T16): xóa xe có lịch sử request = lưu trữ, không xóa cứng.
-- Áp bằng runner: python -m backend.migrations (cả lượt chạy trong một transaction).
ALTER TABLE vehicle ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;

-- Biển số chỉ cần duy nhất trong số xe chưa lưu trữ.
ALTER TABLE vehicle DROP CONSTRAINT IF EXISTS vehicle_plate_number_key;
CREATE UNIQUE INDEX IF NOT EXISTS uq_vehicle_plate_active
    ON vehicle (plate_number) WHERE archived_at IS NULL;
