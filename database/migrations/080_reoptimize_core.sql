-- Ticket 08 (EV-T07b, NEW-N09): tối ưu lại cụm không giữ khóa khi gọi AI.
-- Đồng bộ với schema_19_tables.sql; chạy lại được trên DB mới đã có thay đổi.

-- 1. Lượt tối ưu có kết quả cũ (input_version đã bị lượt mới hơn vượt qua) được đánh dấu
--    SUPERSEDED thay vì COMPLETED: không ghi lịch nào.
ALTER TABLE optimization_job DROP CONSTRAINT IF EXISTS optimization_job_status_check;
ALTER TABLE optimization_job ADD CONSTRAINT optimization_job_status_check
    CHECK (status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED', 'SUPERSEDED'));

-- 2. Đơn giá điện (VND/kWh, từ tariff_book) chốt vào từng slot khi commit: slot đã qua/đang
--    chạy tính tiền theo giá đã lưu, không bị tính lại khi ADMIN đổi biểu giá.
--    Dòng cũ để NULL (chưa từng chốt giá) và được tính theo biểu giá hiện hành.
ALTER TABLE schedule ADD COLUMN IF NOT EXISTS unit_price_vnd NUMERIC(14,2);
ALTER TABLE schedule DROP CONSTRAINT IF EXISTS chk_schedule_unit_price_non_negative;
ALTER TABLE schedule ADD CONSTRAINT chk_schedule_unit_price_non_negative
    CHECK (unit_price_vnd IS NULL OR unit_price_vnd >= 0);
