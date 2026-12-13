# Tiến độ triển khai kế hoạch hoàn thiện sản phẩm

- **Kế hoạch:** `docs/Ke_hoach_sua_loi_2026-12-13.md` (v3, người dùng duyệt toàn bộ Q1–Q13 theo đề xuất ngày 13/12/2026).
- **Nhánh làm việc:** Giai đoạn 0–1 phần 1 ở `feature/hoan-thien-san-pham` (đã merge: monster9k #87, NNA #22; develop → main: monster9k #88, NNA #23). Từ 13/12 tối mỗi phần việc một nhánh tách từ `monster9k/develop`, PR vào develop của cả 2 repo.
- **Quy tắc:** không thêm comment vào code; không commit `pubspec.lock` (4 gói bị hạ), `.env*`; commit message không có dòng ghi công AI; hook commit đòi `dart format` sạch; không đánh dấu xong nếu chưa có kết quả kiểm chứng.

## Cách khôi phục khi bị gián đoạn

1. `git switch feature/hoan-thien-san-pham`, xem `git log --oneline`.
2. Đọc bảng dưới và mục "Bước tiếp theo"; làm tiếp từ đó, không làm lại mục đã "Xong".

## Đo nền (trước khi sửa)

| Hạng mục | Trạng thái | Ghi chú |
|---|---|---|
| Benchmark trước (`benchmark_real.py` trên mã `98b307d`) | Xong | `docs/benchmark/benchmark_before.json` (22 kịch bản × 8 thuật toán × TOU/FLAT, seed 42). Chạy trên bản chụp `git archive 98b307d` trong container ai-tests với `PYTHONPATH=/app` |
| Test trước | Chưa chạy | Có thể chạy `scripts/test.sh all` trên bản chụp `git archive 98b307d` để so số test |

## Trạng thái giai đoạn

| Giai đoạn | Trạng thái | Commit | Kiểm chứng |
|---|---|---|---|
| 0 – Dọn việc đang dở | Xong | `d6016ad`, `071f2f6` | Nút giọt kính + test đã commit; `devtools_options.yaml` vào `.gitignore`; trạm #911 + cổng 1004061 đã xóa khỏi DB (không có schedule/request liên quan) |
| 1 – Lỗi chặn chức năng | Xong | `6845d59`, nhánh `fix/gd1-web-build-sac-ngay` | Xem chi tiết dưới |
| 2 + 6 | Đang làm (phiên song song `gd2-so-lieu-portal`) | | Tiến độ: `docs/tien_do/gd2_gd6.md` |
| 3 + 4 | Đang làm (phiên song song `gd3-thuat-toan`) | | Tiến độ: `docs/tien_do/gd3_gd4.md` |
| 5 + 9 | Đang làm (phiên song song `gd5-nhan-giao-dien`) | | Tiến độ: `docs/tien_do/gd5_gd9.md` |
| 8 | Đang làm (phiên song song `gd8-bao-mat`) | | Tiến độ: `docs/tien_do/gd8.md` |
| 7, 10, bước cuối | Chưa làm | | Làm sau khi 2–6, 8, 9 đã merge (Giai đoạn 7 chạm cùng file với nhiều giai đoạn) |

### Giai đoạn 1 – chi tiết

| Mã | Trạng thái | Kiểm chứng / việc còn lại |
|---|---|---|
| N3 | Xong | Migration 350 + 409 `BENCHMARK_ID_CONFLICT`; test xanh; đã áp lên DB thật |
| N2 | Xong | Widget test bấm điểm trạm ở 360 px, không tràn |
| T9 + V2-26 | Xong | Stack thật 13/12: sửa thêm lỗi seed (6 kịch bản chỉ được đăng ký khi chạy `generate_100k_data.py`, và ghi theo mã cố định 1..6 nên đè `active_requests` của `FORECAST_HISTORY_SIM`). Nay bước `catalog-seed` gọi `scripts/register_benchmark_scenarios.py` (theo tên). Sau build lại: danh sách có 6 kịch bản #2–#7 `SCENARIO_FILE` chạy được; chạy kịch bản 100 request với MASTER_LP/LLF/FCFS → 200, lưu `benchmark_result`. Thuật toán lấy từ AI Engine (8, không còn NSGA_II/CP_SAT). Còn: `code_version` ghi `unknown` vì container backend không có git/`CODE_VERSION` (chuyển Giai đoạn 3, T15) |
| N4 + V2-32 | Xong | Stack thật 13/12: seed nạp 22.286 request / 20.536 phiên mô phỏng. `POST /admin/forecast/train` cụm 1: không bật mô phỏng → 409 `FORECAST_NO_HISTORY`; bật → 200, 672 giờ gần nhất, XGBOOST tốt nhất (MAE 1,71; RMSE 4,24 – số trên dữ liệu MÔ PHỎNG); `POST /admin/forecast` trả 24 giờ `pred_arrivals` |
| T14 | Xong | Stack thật 13/12 (DB máy này không có event kẹt): tạo event PENDING mồ côi #20 lùi 20 phút → worker nhặt, tạo job #11, COMPLETED, event thành PUBLISHED |
| V2-22 | Xong | Router test mới xanh |
| V2-20 | Xong | Ảnh cirruslabs chỉ tới 3.44.0. `Dockerfile.web` cài Flutter 3.47.6 chính thức (`storage.googleapis.com`, kiểm SHA-256) trên `debian:bookworm-slim`. `docker build -f Dockerfile.web` đạt; `docker compose up -d --build` chạy đủ 5 service. Test `test/build_config_test.dart` so phiên bản với mọi workflow CI |
| G2 | Xong | Nút hiện 2 dòng "Sạc ngay / Rời HH:MM · cần N%" (slot kế tiếp + 2 giờ; N = mức sạc mặc định của xe mặc định, 80% nếu chưa đặt), dùng chung hàm với màn Đặt lịch nhanh. Widget test 360 px kiểm nhãn có giá trị và màn Đặt lịch nhận đúng giờ rời, mức %. Chưa xem tận mắt trên web/máy ảo |

Test 13/12 (nhánh `fix/gd1-web-build-sac-ngay`): `flutter test` 264 đạt, `flutter analyze` sạch; `scripts/test.sh all`: backend 404 đạt, AI 280 đạt + 1 lỗi `test_acceptance.py::test_page20` (chi phí 5.700 thay vì 5.500 đ) khi máy đang build image; chạy riêng 3 lần đều đạt → biểu hiện của V2-48 (solver dừng theo đồng hồ thực), đã chuyển cho phiên Giai đoạn 3.

## Bước tiếp theo

1. Theo dõi 4 phiên song song (Giai đoạn 2+6, 3+4, 5+9, 8); mỗi phiên tự PR vào develop của cả 2 repo và ghi tiến độ ở `docs/tien_do/`.
2. Khi các giai đoạn trên đã merge: Giai đoạn 7 (hiệu năng, đo lại), rồi Giai đoạn 10 (dữ liệu trạm cần người dùng duyệt theo Q4).
3. Bước cuối: chạy lại toàn bộ test + benchmark, so với `docs/benchmark/benchmark_before.json`, báo cáo, viết lại README (V2-12), rà soát code, gộp develop → main.
