-- EV-T07a (ticket 09): khóa idempotency của POST /requests theo từng người dùng.
-- Trước đây idempotency_key UNIQUE toàn cục: hai người dùng cùng khóa đụng nhau, và trả
-- lại request cũ theo khóa sẽ lộ request của người khác. Nay UNIQUE (user_id, idempotency_key)
-- và lưu request_hash (SHA-256 hex của payload đã chuẩn hóa) để phân biệt "gửi lại đúng
-- yêu cầu cũ" với "dùng lại khóa cho yêu cầu khác" (422 IDEMPOTENCY_KEY_REUSED).
-- Đồng bộ với database/schema_19_tables.sql. Idempotent: chạy lại trên DB mới không đổi gì.

ALTER TABLE charging_request ADD COLUMN IF NOT EXISTS request_hash CHAR(64);

ALTER TABLE charging_request DROP CONSTRAINT IF EXISTS charging_request_idempotency_key_key;

CREATE UNIQUE INDEX IF NOT EXISTS uq_charging_request_user_idempotency
    ON charging_request (user_id, idempotency_key);
