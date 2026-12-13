# Tiến độ triển khai kế hoạch hoàn thiện sản phẩm

- **Kế hoạch:** `docs/Ke_hoach_sua_loi_2026-12-13.md` (v3, người dùng duyệt toàn bộ Q1–Q13 theo đề xuất ngày 13/12/2026).
- **Nhánh làm việc:** `feature/hoan-thien-san-pham` (tách từ `feature/mobile-map-nav-location` @ `98b307d`). Commit cục bộ theo giai đoạn; push một lần ở cuối khi mọi kiểm thử bắt buộc đã đạt.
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
| 1 – Lỗi chặn chức năng | Đang làm (6/8 mục) | `6845d59` | Xem chi tiết dưới |
| 2 → 10, bước cuối | Chưa làm | | |

### Giai đoạn 1 – chi tiết

| Mã | Trạng thái | Kiểm chứng / việc còn lại |
|---|---|---|
| N3 | Xong | Migration 350 + 409 `BENCHMARK_ID_CONFLICT`; test xanh; đã áp lên DB thật |
| N2 | Xong | Widget test bấm điểm trạm ở 360 px, không tràn |
| T9 + V2-26 | Xong phần code | Test backend + widget xanh. Còn: chạy thật kịch bản 100 request từ UI sau khi build lại stack |
| N4 + V2-32 | Xong | Test xanh; DB thật đã nạp 22.286 request / 20.536 phiên mô phỏng (scenario 8). Còn: chạy dự báo trên UI sau khi build lại |
| T14 | Xong (sửa tận gốc: worker nhặt event PENDING mồ côi > 10 phút) | Test xanh. Còn: sau khi build lại worker, kiểm 2 event PENDING mồ côi trên DB thật thành PUBLISHED |
| V2-22 | Xong | Router test mới xanh |
| V2-20 | Đang làm, chưa đổi file | Tag `ghcr.io/cirruslabs/flutter:3.47.6` không tồn tại (trang tag đầu dừng ở 3.44.0; trang sau cần đọc header `Link`). Hướng: tìm tag đúng hoặc cài Flutter 3.47.6 bản chính thức trong `Dockerfile.web`; thêm test so phiên bản với `flutter-version` trong `.github/workflows/*.yml`; build thử service `web` |
| G2 | Chưa làm | `station_detail_screen.dart:130` nút "Sạc ngay" điền giờ rời + % pin thật, kèm widget test |

Test lúc dừng: `flutter test` toàn bộ xanh, `flutter analyze` sạch; backend chạy theo file đã sửa xanh. Chưa chạy `scripts/test.sh all`.

## Bước tiếp theo

1. V2-20, rồi G2.
2. `scripts/test.sh all` + `flutter test`; `docker compose up -d --build`; kiểm 3 mục "Còn" ở bảng trên trên DB thật; ghi kết quả, đánh dấu Giai đoạn 1 xong, commit.
3. Giai đoạn 2 (N1 + V2-33 trước).
