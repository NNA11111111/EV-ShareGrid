-- Review 11/12 (CLAUDE.md §6.7, ticket 15): lưu lý do AI trả khi không dùng được nghiệm của
-- thuật toán chính (FallbackReason của ai_engine/schemas.py: THRESHOLD_EXCEEDED,
-- TIME_BUDGET_EXHAUSTED, SEED_NOT_IMPROVED, SOLVER_ERROR). NULL = không fallback (NONE) hoặc
-- lượt cũ ghi trước migration này. Trả ra ở GET /api/v1/admin/runs.
-- Đồng bộ với schema_19_tables.sql; chạy lại được trên DB mới đã có thay đổi.

ALTER TABLE optimization_run ADD COLUMN IF NOT EXISTS fallback_reason VARCHAR(30);
