-- Ticket 17 (EV-T12a, D-09): nhật ký thao tác ADMIN/HOST (bảng thứ 20) và trạng thái
-- kiểm duyệt trạm. Đồng bộ với schema_19_tables.sql; chạy lại được trên DB mới đã có thay đổi.

-- 1. audit_log: ai (id + vai trò + email chụp lúc làm), khi nào, đối tượng, cũ -> mới.
--    Không FK tới app_user: nhật ký phải sống lâu hơn tài khoản và không chặn xóa/khóa user.
CREATE TABLE IF NOT EXISTS audit_log (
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
CREATE INDEX IF NOT EXISTS idx_audit_log_created ON audit_log (created_at DESC, audit_id DESC);
CREATE INDEX IF NOT EXISTS idx_audit_log_entity ON audit_log (entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_actor ON audit_log (actor_user_id, created_at DESC);

-- 2. Trạm bị ADMIN từ chối (REJECTED, HOST sửa lại để gửi duyệt lại) hoặc khóa (LOCKED,
--    chỉ ADMIN duyệt lại mới mở). Ràng buộc cũ không có tên nên PostgreSQL đặt
--    charging_station_status_check.
ALTER TABLE charging_station DROP CONSTRAINT IF EXISTS charging_station_status_check;
ALTER TABLE charging_station ADD CONSTRAINT charging_station_status_check
    CHECK (status IN ('PENDING', 'ACTIVE', 'MAINTENANCE', 'OFFLINE', 'REJECTED', 'LOCKED'));

-- 3. HOST đặt cả trạm MAINTENANCE/OFFLINE kèm thời điểm dự kiến hoạt động lại.
ALTER TABLE charging_station ADD COLUMN IF NOT EXISTS expected_back_at TIMESTAMPTZ;
ALTER TABLE charging_station DROP CONSTRAINT IF EXISTS ck_station_expected_back_at_inactive;
ALTER TABLE charging_station ADD CONSTRAINT ck_station_expected_back_at_inactive
    CHECK (status IN ('MAINTENANCE', 'OFFLINE') OR expected_back_at IS NULL);
