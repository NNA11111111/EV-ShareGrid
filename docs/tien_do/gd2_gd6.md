# Tiến độ Giai đoạn 2 và 6 (phiên GĐ2+6)

Căn cứ: `docs/Ke_hoach_sua_loi_2026-12-13.md` mục 5 (GĐ2), mục 9 (GĐ6), Phụ lục A/B.

## Giai đoạn 2 – Số liệu đúng

Nhánh `fix/gd2-so-lieu-theo-trang-thai`, rebase lên `monster9k/develop` @ `edd11b9` (sau GĐ1 #91, GĐ8 #90).

- PR monster9k/ev-sharegrid#89 · PR NNA11111111/EV-ShareGrid#26 (cherry-pick cùng 3 commit). CI #89 xanh trước rebase; chưa squash-merge (lệnh merge bị chặn, chờ người dùng duyệt).

| Mã | Trạng thái | Việc đã làm |
|---|---|---|
| N1 + V2-33 | Xong | `backend/schedule_scope.py`: quy tắc chung "slot còn hiệu lực" (PENDING/SCHEDULED/CONFIRMED giữ lịch; CHARGING/DONE chỉ slot chồng phiên sạc thật; CANCELLED/NO_SHOW/FAILED không còn slot). Áp cho `GET /requests/{id}/schedule`, lịch tại trạm của HOST (trả thêm `port_code`, `request_status`), đỉnh công suất Báo cáo tháng, cổng trống ở `/stations`. DONE lấy số từ `charging_session` (`figures_source=SESSION`, khối `actual`). App: băng trạng thái, ẩn ô dự kiến, "Pin lúc rút", "Tiền điện thực tế", bỏ câu "API chưa trả về slot sạc". |
| V2-07 | Xong | Hủy request nhả cả slot đang diễn ra. |
| V2-02 | Xong | Năng lượng/tiền/SOC phiên tính từ lúc check-in theo tỷ lệ trong slot (Q6 = A). |
| V2-09 | Xong | `/requests/me` trả `committed_kwh`; hộp thoại "Báo đến trễ" cảnh báo sẽ bỏ cam kết. |
| V2-05 | Xong | Chỉ thêm test (tiết kiệm âm không hiện số âm). |

Kiểm chứng:
- `backend/tests/test_schedule_by_status.py`: 3 trạng thái × 3 API (lịch request, lịch trạm, đỉnh báo cáo tháng), DONE từ phiên thật, check-in giữa slot (2,625 kWh thay vì 3,5 kWh), hủy nhả slot hiện tại.
- `scripts/test.sh backend`: 413 passed (trước rebase), 424 passed (sau rebase lên GĐ1 + GĐ8). `flutter analyze`: sạch. `flutter test`: 270 passed (gồm test mới ở `schedule_result_screen_test.dart`, `session_lifecycle_test.dart`).
- Chưa làm: thử lại #10, #11, #12 trên máy ảo (cần stack chạy thật; phiên này không chạy `docker compose up` stack chính).

## Giai đoạn 6 – Cổng Chủ trạm và Quản trị

Nhánh `feature/gd6-cong-chu-tram-quan-tri` (hook pre-push chỉ nhận `feature/`, không nhận `feat/`), xếp trên nhánh GĐ2 (cùng sửa `host_report.py`, `host_schedule_screen.dart`); sau khi GĐ2 merge thì rebase lại lên `develop`.

- PR monster9k/ev-sharegrid#95 · PR NNA11111111/EV-ShareGrid#28 (cherry-pick cùng commit, xếp trên NNA #26). Chưa merge.
- `scripts/test.sh backend`: 442 passed.

| Mã | Trạng thái | Việc đã làm |
|---|---|---|
| T13 + V2-31 | Xong | `PATCH /admin/stations/{id}/verify` chặn 409 `STATION_POWER_MISSING` (trần trạm ≤ 0) và `STATION_NO_ACTIVE_PORT`. `GET /admin/stations` trả `review_warnings` (chặn: thiếu tọa độ, 0 kW, không cổng ACTIVE; cảnh báo: khác tỉnh với cụm, trần trạm > trần cụm), kèm `cluster_province`, `cluster_grid_limit_kw`, `port_count`, `active_port_count`, `source_type`. Màn Duyệt trạm: cảnh báo đỏ/cam trên thẻ, ẩn nút duyệt khi có lỗi chặn, hộp thoại xác nhận tóm tắt trạm. |
| T10 | Xong | Lưới cổng × slot 15 phút (`lib/widgets/station_slot_grid.dart`), hàng P1, P2, P10 sắp theo số; chọn ngày; danh sách slot hiện mã cổng. Nhớ trạm đang chọn giữa các trang chủ trạm (`HostStationMemory`). |
| T12 | Xong | Chú thích Báo cáo tháng (JSON, CSV, app) không còn tên cột DB / mã trạng thái ("Chưa tính phí dịch vụ vì chưa chốt cách thu…", "Tỷ lệ không đến", "yêu cầu hoàn thành"). |
| V2-03 | Xong | CSV báo cáo tháng: ô chữ bắt đầu bằng `=`, `+`, `-`, `@`, tab, CR được thêm tiền tố `'`; ô số giữ nguyên. |
| T14 (app) | Xong | Màn Giám sát solver: giờ không phải hôm nay kèm ngày (`10/12 18:01`); cảnh báo cụm có event chờ hơn 1 giờ. |
| T16 | Xong | Trạm của tôi: ô tìm (tên, địa chỉ, tỉnh, mã), lọc trạng thái, trạm mới nhất lên đầu, nút "Lịch sạc"; form đăng ký có "Chọn vị trí trên bản đồ" (`lib/widgets/location_picker.dart`); ô chọn trạm ở các trang gõ để tìm (`DropdownMenu` lọc). |
| V2-17 (code) | Xong | Trạm chủ trạm tự đăng ký: `source_type = 'REAL'`, `source_ref = 'HOST_SELF_DECLARED'` (khớp `field_sources` NHA_VAN_HANH). Migration `360_host_station_source_type.sql` sửa các trạm chủ trạm tạo trước đây còn `SURVEY` (điều kiện chặt: không `source_ref`, không `osm_id`, `field_sources` đúng mẫu form). Không đổi số liệu trạm thật (T8/Q4 để GĐ10). |
| V2-28 (cổng quản lý) | Xong | Nhãn "Cổng: n (m hoạt động)"; trạm chưa duyệt hiện "Chủ trạm khai" thay "Xác nhận"; chưa có tọa độ hiện "Tọa độ: chưa có"; màn Biểu giá hỏi lại khi rời trang hoặc đổi cụm mà chưa lưu (`onExit` của route). |

Kiểm chứng:
- `backend/tests/test_station_review.py` (12 test): chặn duyệt 0 kW / không cổng ACTIVE (MAINTENANCE, OFFLINE, không có cổng), duyệt trạm đủ điều kiện, cảnh báo khác tỉnh / vượt trần cụm, biến thể tên tỉnh không cảnh báo nhầm, `source_type` trạm chủ trạm, migration 360 chỉ đổi trạm đúng mẫu.
- `backend/tests/test_host_report.py`: chú thích không chứa tên cột, CSV chặn công thức (5 mẫu).
- Flutter: `host_stations_schedule_test.dart` (tìm/lọc/sắp xếp, chọn tọa độ trên bản đồ, lưới P1/P2/P10, nhớ trạm), `three_role_flow_test.dart` (hộp thoại duyệt, cảnh báo, Để sau), `admin_tariff_editor_test.dart` (hỏi khi rời), `admin_solver_screen_test.dart` (ngày giờ, cảnh báo > 1 giờ), `source_badge_test.dart`.
- `flutter analyze` sạch, `flutter test` 285 passed.

Còn lại / ghi chú:
- T14 phần worker nhặt event PENDING mồ côi đã làm ở GĐ1 (không thuộc phiên này).
- Chưa thử trên máy ảo / web thật (phiên này không chạy stack chính).
- Ô chọn trạm có tìm kiếm dùng `DropdownMenu` của Material; nếu cần chọn tọa độ ngoại tuyến (không tải được ô bản đồ OSM) vẫn nhập tay vĩ độ/kinh độ được.
