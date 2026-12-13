-- Review 11/12 (CLAUDE.md §8 "0 kết quả stale được commit"): bộ đếm thay đổi input của cụm.
-- backend.jobs.enqueue_optimization tăng input_seq trong cùng transaction với thay đổi của route
-- (đặt lịch, hủy, cổng/trạm đổi trạng thái, sửa trạm, đổi trần cụm, biểu giá...).
-- backend.reoptimize đọc input_seq trước khi dựng snapshot và đọc lại (FOR UPDATE) dưới khóa cụm
-- lúc commit: khác nhau → kết quả cũ, job SUPERSEDED, job QUEUED mới giải lại.
-- Đồng bộ với schema_19_tables.sql; chạy lại được trên DB mới đã có thay đổi.

ALTER TABLE grid_cluster ADD COLUMN IF NOT EXISTS input_seq BIGINT NOT NULL DEFAULT 0;
