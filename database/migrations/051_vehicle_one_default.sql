-- NEW-T20: mỗi người dùng tối đa một xe mặc định trong số xe chưa lưu trữ.
-- Đặt sau 050_vehicle_archive.sql vì điều kiện dùng cột archived_at.
-- Áp bằng runner: python -m backend.migrations (cả lượt chạy trong một transaction).

-- Dữ liệu cũ có nhiều xe mặc định (đua giữa hai lần đặt mặc định): giữ xe có vehicle_id
-- nhỏ nhất, các xe khác thành không mặc định. Chỉ đổi cờ, không xóa dòng nào.
UPDATE vehicle v SET is_default = FALSE
WHERE v.is_default AND v.archived_at IS NULL
  AND EXISTS (
      SELECT 1 FROM vehicle older
      WHERE older.user_id = v.user_id AND older.is_default AND older.archived_at IS NULL
        AND older.vehicle_id < v.vehicle_id
  );

DROP INDEX IF EXISTS uq_vehicle_default_per_user;
CREATE UNIQUE INDEX uq_vehicle_default_per_user
    ON vehicle (user_id) WHERE is_default AND archived_at IS NULL;
