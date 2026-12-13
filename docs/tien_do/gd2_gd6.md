# Tiến độ Giai đoạn 2 và 6 (phiên GĐ2+6)

Căn cứ: `docs/Ke_hoach_sua_loi_2026-12-13.md` mục 5 (GĐ2), mục 9 (GĐ6), Phụ lục A/B.

## Giai đoạn 2 – Số liệu đúng

Nhánh `fix/gd2-so-lieu-theo-trang-thai` (tách từ `monster9k/develop` @ `d8abab5`).

| Mã | Trạng thái | Việc đã làm |
|---|---|---|
| N1 + V2-33 | Xong | `backend/schedule_scope.py`: quy tắc chung "slot còn hiệu lực" (PENDING/SCHEDULED/CONFIRMED giữ lịch; CHARGING/DONE chỉ slot chồng phiên sạc thật; CANCELLED/NO_SHOW/FAILED không còn slot). Áp cho `GET /requests/{id}/schedule`, lịch tại trạm của HOST (trả thêm `port_code`, `request_status`), đỉnh công suất Báo cáo tháng, cổng trống ở `/stations`. DONE lấy số từ `charging_session` (`figures_source=SESSION`, khối `actual`). App: băng trạng thái, ẩn ô dự kiến, "Pin lúc rút", "Tiền điện thực tế", bỏ câu "API chưa trả về slot sạc". |
| V2-07 | Xong | Hủy request nhả cả slot đang diễn ra. |
| V2-02 | Xong | Năng lượng/tiền/SOC phiên tính từ lúc check-in theo tỷ lệ trong slot (Q6 = A). |
| V2-09 | Xong | `/requests/me` trả `committed_kwh`; hộp thoại "Báo đến trễ" cảnh báo sẽ bỏ cam kết. |
| V2-05 | Xong | Chỉ thêm test (tiết kiệm âm không hiện số âm). |

Kiểm chứng:
- `backend/tests/test_schedule_by_status.py`: 3 trạng thái × 3 API (lịch request, lịch trạm, đỉnh báo cáo tháng), DONE từ phiên thật, check-in giữa slot (2,625 kWh thay vì 3,5 kWh), hủy nhả slot hiện tại.
- `scripts/test.sh backend`: 413 passed. `flutter analyze`: sạch. `flutter test`: 270 passed (gồm test mới ở `schedule_result_screen_test.dart`, `session_lifecycle_test.dart`).
- Chưa làm: thử lại #10, #11, #12 trên máy ảo (cần stack chạy thật; phiên này không chạy `docker compose up` stack chính).

## Giai đoạn 6 – Cổng Chủ trạm và Quản trị

Chưa bắt đầu.
