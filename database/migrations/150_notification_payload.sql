-- Ticket 15 (EV-T10): thông báo đổi lịch kèm diff có cấu trúc.
-- payload_json của SCHEDULE_CHANGED: version mới/cũ, đoạn cổng–giờ cũ và mới, shortfall, lý do (trigger).
-- Dòng cũ để NULL. Đồng bộ với schema_19_tables.sql; chạy lại được trên DB mới đã có thay đổi.
ALTER TABLE notification ADD COLUMN IF NOT EXISTS payload_json JSONB;
