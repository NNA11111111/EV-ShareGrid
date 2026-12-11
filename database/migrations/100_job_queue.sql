-- Ticket 10 (EV-T07c): optimization_job là hàng đợi (không Kafka), worker claim bằng
-- FOR UPDATE SKIP LOCKED, lease + fencing token; outbox_event FAILED được thử lại có backoff.
-- Đồng bộ với schema_19_tables.sql; chạy lại được trên DB mới đã có thay đổi.

-- 1. Job: nguyên nhân gần nhất, các request/event đã gộp vào (coalesce), token fencing,
--    lỗi cuối và job kế tiếp khi job này bị thay (SUPERSEDED, hoặc FAILED rồi được xếp lại).
ALTER TABLE optimization_job ADD COLUMN IF NOT EXISTS trigger_type VARCHAR(50);
ALTER TABLE optimization_job ADD COLUMN IF NOT EXISTS request_ids BIGINT[] NOT NULL DEFAULT '{}';
ALTER TABLE optimization_job ADD COLUMN IF NOT EXISTS event_ids BIGINT[] NOT NULL DEFAULT '{}';
ALTER TABLE optimization_job ADD COLUMN IF NOT EXISTS lease_token VARCHAR(64);
ALTER TABLE optimization_job ADD COLUMN IF NOT EXISTS error_code VARCHAR(50);
ALTER TABLE optimization_job ADD COLUMN IF NOT EXISTS error_message TEXT;
ALTER TABLE optimization_job ADD COLUMN IF NOT EXISTS superseded_by_job_id BIGINT
    REFERENCES optimization_job(job_id);

-- Tối đa một job QUEUED mỗi cụm: sự kiện mới gộp vào job đang chờ (ON CONFLICT).
CREATE UNIQUE INDEX IF NOT EXISTS uq_optimization_job_cluster_queued
    ON optimization_job (cluster_id) WHERE status = 'QUEUED';
CREATE INDEX IF NOT EXISTS idx_optimization_job_claim
    ON optimization_job (status, queued_at, job_id);
CREATE INDEX IF NOT EXISTS idx_optimization_job_request_ids
    ON optimization_job USING GIN (request_ids);

-- 2. Outbox: lần thử kế tiếp và lỗi cuối. Trạng thái: PENDING (đang chờ job), PUBLISHED
--    (đã có lịch phản ánh sự kiện), FAILED (sẽ thử lại lúc next_attempt_at), DEAD (hết lượt thử).
ALTER TABLE outbox_event ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ;
ALTER TABLE outbox_event ADD COLUMN IF NOT EXISTS last_error TEXT;
CREATE INDEX IF NOT EXISTS idx_outbox_event_retry ON outbox_event (status, next_attempt_at);
