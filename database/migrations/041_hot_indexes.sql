-- EV-T09: index cho truy vấn nóng (đồng bộ với schema_19_tables.sql).
-- Áp bằng runner: python -m backend.migrations (cả lượt chạy trong một transaction).
-- Không dùng CONCURRENTLY vì runner bọc transaction; bảng demo nhỏ nên khóa ghi rất ngắn.
-- Kiểm chứng: backend/tests/test_seed_constraints.py (EXPLAIN trên data/scenario_10000_requests.csv).

-- Trạm ACTIVE theo cụm (snapshot tối ưu, GET /stations).
CREATE INDEX IF NOT EXISTS idx_charging_station_cluster_status ON charging_station (cluster_id, status);
-- Pool request theo cụm + trạng thái; kiểm trùng giờ cùng xe; GET /requests/me.
CREATE INDEX IF NOT EXISTS idx_charging_request_cluster_status ON charging_request (cluster_id, status);
CREATE INDEX IF NOT EXISTS idx_charging_request_vehicle_arrival ON charging_request (vehicle_id, arrival_time);
CREATE INDEX IF NOT EXISTS idx_charging_request_user ON charging_request (user_id);
-- Kết quả và lịch của một request (GET /requests/{id}/schedule, so version); lịch theo run.
CREATE INDEX IF NOT EXISTS idx_run_request_request ON run_request (request_id);
CREATE INDEX IF NOT EXISTS idx_schedule_request_slot ON schedule (request_id, slot_start);
CREATE INDEX IF NOT EXISTS idx_schedule_run ON schedule (run_id);
-- kWh đã nạp theo request (snapshot); thông báo theo người dùng.
CREATE INDEX IF NOT EXISTS idx_charging_session_request ON charging_session (request_id);
CREATE INDEX IF NOT EXISTS idx_notification_user_created ON notification (user_id, created_at DESC);
