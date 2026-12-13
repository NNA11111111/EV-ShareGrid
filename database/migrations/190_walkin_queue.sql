-- Ticket 19 (EV-T13): walk-in và hàng chờ ảo theo trạm.
-- Walk-in là charging_request bình thường (arrival = lúc gửi) cộng trạng thái hàng chờ:
--   WAITING  chờ cổng rảnh (thứ tự theo walkin_queued_at, ETA tính khi đọc);
--   HELD     tới lượt: held_port_id được giữ tới hold_expires_at (15–20'), snapshot khóa cổng này;
--   SEATED   đã check-in; EXPIRED  hết giờ giữ mà chưa check-in (request → NO_SHOW).
-- Đồng bộ với schema_19_tables.sql; chạy lại được trên DB mới đã có thay đổi.

ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS is_walk_in BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS walkin_status VARCHAR(10);
ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS walkin_queued_at TIMESTAMPTZ;
ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS held_port_id BIGINT REFERENCES port(port_id);
ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS hold_expires_at TIMESTAMPTZ;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_request_walkin') THEN
        ALTER TABLE charging_request ADD CONSTRAINT chk_request_walkin CHECK (
            (NOT is_walk_in AND walkin_status IS NULL AND walkin_queued_at IS NULL
                AND held_port_id IS NULL AND hold_expires_at IS NULL)
            OR (is_walk_in AND walkin_queued_at IS NOT NULL AND walkin_status IN ('WAITING', 'HELD', 'SEATED', 'EXPIRED')
                AND (walkin_status <> 'HELD' OR (held_port_id IS NOT NULL AND hold_expires_at IS NOT NULL)))
        );
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_request_walkin_queue
    ON charging_request (station_id, walkin_queued_at, request_id)
    WHERE walkin_status IN ('WAITING', 'HELD');
