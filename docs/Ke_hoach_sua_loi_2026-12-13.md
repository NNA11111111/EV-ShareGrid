# Kế hoạch hoàn thiện sản phẩm sau đợt test 13/12/2026

- **Nguồn lỗi:**
  - `docs/Danh_gia_luong_app_2026-12-13.pdf` (Tài xế) và `docs/Danh_gia_toan_dien_app_2026-12-13.pdf` (3 vai trò) – mã **N / T / G**.
  - Sổ phát hiện đánh giá lần 2 của bạn (`PHAT_HIEN.md`) – mã **V2-xx** giữ nguyên để dễ đối chiếu. Kết quả kiểm chứng từng mục ở **Phụ lục B**.
- **Phiên bản:** v3 (13/12/2026). Ưu tiên **hoàn thiện sản phẩm và chất lượng tốt nhất**, không bám hạn nộp.
- **Trạng thái:** bản đề xuất, **chưa sửa gì** trong code hay dữ liệu. Bạn duyệt mục 2; sau khi bạn đồng ý tôi mới bắt đầu, lần lượt từng giai đoạn.
- **Đơn vị thời gian:** "phiên" = khoảng 1 giờ làm việc.

---

## 1. Nguyên tắc và tóm tắt

**Nguyên tắc làm**

1. **Đúng trước, nhanh sau, đẹp sau cùng.** Thứ tự: chức năng không dùng được → số liệu sai → thuật toán sai → lịch không ổn định → thông báo/nhãn → hiệu năng → bảo mật → giao diện.
2. **Sửa tận gốc.** Mỗi lỗi sửa đủ các lớp liên quan: backend + AI + app + test + dữ liệu seed/migration. Không vá riêng trên DB của máy này.
3. **Có bằng chứng.** Mỗi lỗi có test tái hiện (đỏ trước, xanh sau). Lỗi thuật toán có thêm bộ test hồi quy (vét cạn bài nhỏ, quan hệ biến đổi) để không tái phát. Lỗi hiệu năng phải **đo lại** sau khi sửa.
4. **Không bịa số.** Benchmark, số tải chỉ công bố khi đo thật, kèm scenario, seed, code_version, cấu hình máy.
5. **Giữ phạm vi đã chốt.** Không đưa lại solar, tải thiết yếu, thời tiết; NSGA-II và CP-SAT vẫn ngoài phạm vi.
6. **Không thêm comment vào code.** Lý do mỗi thay đổi ghi trong commit message và mô tả PR.

**Khối lượng**

| Nguồn | Tổng | Còn phải sửa | Ghi chú |
|---|---|---|---|
| PDF (N / T / G) | 33 | 33 | 4 nghiêm trọng, 16 trung bình, 13 nhẹ |
| PHAT_HIEN.md (V2-xx) | 57 | 49 mục mới hoặc mở rộng | 3 đã sửa (V2-21, V2-25, V2-54), 1 đã xử lý ở app (V2-05), 1 chưa tái hiện (V2-27), 3 trùng hẳn lỗi PDF (V2-32 = N4, V2-33 = N1, V2-17 ⊂ T8) |
| Việc dọn dẹp | 4 | 4 | Commit nút giọt kính, file rác, dữ liệu test, tài liệu |

| Giai đoạn | Nội dung | Ước lượng |
|---|---|---|
| 0 | Dọn việc đang dở | 0,5 phiên |
| 1 | Lỗi chặn chức năng | 2,5–3 phiên |
| 2 | Số liệu đúng (lịch theo trạng thái, năng lượng phiên sạc) | 3–4 phiên |
| 3 | Thuật toán xếp lịch (AI) đúng và ổn định | 9–12 phiên |
| 4 | Lịch ổn định và thông báo đổi lịch | 2–3 phiên |
| 5 | Thông báo lỗi, nhãn, định dạng thống nhất | 2,5–3 phiên |
| 6 | Cổng Chủ trạm và Quản trị | 5–6 phiên |
| 7 | Hiệu năng và mở rộng tải (kèm đo lại) | 7–9 phiên |
| 8 | Bảo mật và vận hành | 2,5–3 phiên |
| 9 | Giao diện nhẹ và trợ năng | 2,5–3 phiên |
| 10 | Dữ liệu trạm, test còn thiếu, web máy tính | 3–4 phiên |
| | **Tổng** | **khoảng 40–50 phiên** |

---

## 2. Cần bạn quyết định

| # | Câu hỏi | Lựa chọn | Đề xuất |
|---|---|---|---|
| Q1 | Dọn dữ liệu test (trạm #911, cổng P1, 6 dòng audit, job #26–#29) | **A.** Xóa có chọn lọc bằng SQL: cổng P1 (port_id 1004061) rồi trạm #911; giữ audit log và job · **B.** Khôi phục bản sao lưu DB · **C.** Để nguyên | **A**. Bản sao lưu được lấy **trước** lúc đặt lại mật khẩu host1/admin (21:28 so với 21:29), khôi phục sẽ đưa mật khẩu về bản cũ. |
| Q2 | Cách sửa N1 / V2-33 (lịch của request đã hủy / không đến / đã xong hiện như còn hiệu lực) | **A.** Lọc theo trạng thái request **khi đọc** · **B.** Nhả luôn cả slot đã qua khi NO_SHOW/CANCELLED | **A**: không đổi máy trạng thái, khớp nguyên tắc "không xóa lịch sử". |
| Q3 | Dữ liệu cho Dự báo nhu cầu (N4 / V2-32) | **A.** Đưa bộ sinh lịch sử check-in mô phỏng (`scripts/generate_checkin_history.py`, nhãn SIMULATED) vào bước seed + công tắc "Dùng lịch sử mô phỏng" trên màn Dự báo · **B.** Chỉ đổi lỗi 409 thành màn trống có hướng dẫn | **A**. Báo cáo tháng chủ trạm đã đếm riêng số mô phỏng; sẽ kiểm lại để số thật không bị lẫn. |
| Q4 | Dữ liệu trạm: trần trạm = tổng danh định cổng (T8 / V2-17); 6 trạm Hải Phòng / Cần Thơ trong cụm Đà Nẵng | **A.** Tôi rà theo nguồn sẵn có, lập bảng đề xuất; **bạn hoặc người phụ trách dữ liệu duyệt** rồi mới nạp · **B.** Giữ nguyên, chỉ gắn nhãn "Giả định" | **A**. Chờ duyệt thì vẫn gắn nhãn "Giả định" ở màn tài xế. Tôi không tự đổi số khi không có nguồn. |
| Q5 | Thuật toán: MILP_MPC rơi về LLF (T15); đường mặc định (nay là MASTER_LP) dùng chung các nguyên nhân gốc V2-35/36/45 | **A.** Sửa nguyên nhân gốc trong code dùng chung (Giai đoạn 3), đo lại tất cả thuật toán, **rồi mới chốt** đường mặc định theo số đo · **B.** Giữ MASTER_LP làm mặc định, chỉ sửa lỗi | **A**. Nếu MILP không thể giải trong ngân sách hợp lý ở 100 request, tôi dừng lại báo bạn kèm số đo và các hướng để bạn chọn. |
| Q6 | Năng lượng / tiền của phiên sạc (V2-02): đang tính cả slot dù check-in giữa slot | **A.** Tính từ lúc check-in (theo tỷ lệ thời gian trong slot) · **B.** Giữ tính cả slot nhưng ghi rõ trên màn hình | **A**: đúng với thực tế, tránh tính tiền phần chưa nạp. |
| Q7 | Chính sách ổn định lịch (V2-14, V2-18) | **A.** Gửi cả lịch tương lai đã công bố cho AI để phạt thay đổi; chỉ ghi version mới cho request có lịch đổi; chỉ thông báo khi giờ bắt đầu/kết thúc hoặc cổng đổi · **B.** Chỉ bớt ghi version thừa | **A**. Kèm tie-break theo `request_id` (Giai đoạn 3) để hai xe giống hệt không đổi chỗ qua lại. |
| Q8 | Phạm vi hiệu năng (V2-13, V2-49–53) | **A.** Sửa cấu hình và mã (nhiều tiến trình, backpressure 503 có `Retry-After`, kiểm khả thi chạy nền, SSE gom truy vấn, phân trang, chỉ mục) rồi **đo lại** E2/E3/SOAK · **B.** Chỉ ghi là hạn chế đã biết | **A**. Không ghi "đạt 10.000" nếu số đo chưa đạt. |
| Q9 | Lưu token trên web (V2-29) | **A.** Giữ `localStorage`, thêm CSP + header bảo mật ở Nginx, rút thời hạn token · **B.** Chuyển sang cookie httpOnly (đổi cơ chế đăng nhập cả backend lẫn app) | **A** cho đợt này; B ghi vào lộ trình nếu cần. |
| Q10 | Giới hạn đăng nhập theo IP (V2-08, V2-44) | **A.** Chỉ tin `X-Forwarded-For` từ proxy cụ thể; nâng giới hạn theo IP (ví dụ 1.000/phút) vì NAT trường học, giữ chặt giới hạn theo tài khoản; ghi rõ giới hạn tính theo từng tiến trình · **B.** Thêm kho đếm dùng chung (bảng PostgreSQL) cho nhiều tiến trình | **A** trước; B chỉ khi chạy nhiều bản sao (Giai đoạn 7). |
| Q11 | Quy trình Git | **A.** Commit nút giọt kính vào `feature/mobile-map-nav-location`, push và mở PR vào `develop`; sau khi merge, mỗi giai đoạn tách nhánh mới từ `develop` · **B.** Xếp chồng các nhánh | **A**. |
| Q12 | Commit 2 PDF đánh giá, file kế hoạch này (và `PHAT_HIEN.md` nếu bạn muốn) vào `docs/`? | **A.** Commit · **B.** Chỉ để trên máy | **A**. |
| Q13 | Nhịp duyệt | **A.** Mỗi giai đoạn một PR, bạn duyệt và merge rồi mới sang giai đoạn sau · **B.** Làm liền nhiều giai đoạn, duyệt một lần | **A**. Giai đoạn 3 và 7 lớn sẽ chia 2–3 PR. |

---

## 3. Giai đoạn 0 – Dọn việc đang dở (0,5 phiên)

| # | Việc | Chi tiết |
|---|---|---|
| 0.1 | Commit nút giọt kính trên thanh tab | `lib/widgets/glass.dart` + `test/glass_nav_bar_test.dart` trên nhánh `feature/mobile-map-nav-location`. **Không** commit `pubspec.lock` (4 gói bị hạ do Flutter SDK cũ). Push + PR khi bạn đồng ý (Q11). |
| 0.2 | File rác | Thêm `devtools_options.yaml` vào `.gitignore`. |
| 0.3 | Dữ liệu test | Theo Q1. Bản sao lưu `C:\Users\Admin\AppData\Local\Temp\claude\s\646865557650\scratchpad\db_backup_before_host_admin_test.dump` nằm trong thư mục tạm; muốn giữ thì chép ra chỗ bền. |
| 0.4 | Tài liệu | Theo Q12. |

---

## 4. Giai đoạn 1 – Lỗi chặn chức năng (2,5–3 phiên)

| Mã | Việc | File chính | Kiểm chứng |
|---|---|---|---|
| N3 | Migration `350_sync_seed_sequences.sql` đẩy sequence mọi bảng seed lên `GREATEST(max_id, last_value)`; tách `UniqueViolation` thành 409 thay cho 503 chung | `database/migrations/`, `backend/routes/admin_benchmark.py:288` | Test migration + API; chạy benchmark "Trang 20" trên máy ảo |
| N2 | Thẻ xem nhanh trên bản đồ: `AppButton(expand: false)`; rà các `AppButton` khác trong `Row` | `lib/screens/user/map_screen.dart:348` | Widget test bấm điểm trạm |
| T9 + V2-26 | Danh sách thuật toán lấy từ backend (backend đọc `GET /health` của AI, trả trong `GET /admin/benchmark/scenarios`); bỏ NSGA_II / CP_SAT / MILP. Kịch bản 100…10.000 Balanced/Hot-spot chạy được từ Benchmark Lab (đăng ký vào `simulation_scenario` từ bộ sinh kịch bản có sẵn) | `admin_benchmark_screen.dart:16-29`, `backend/routes/admin_benchmark.py`, `scripts/benchmark_scenarios.py` | Test so chip với enum; chạy kịch bản 100 request từ UI |
| N4 + V2-32 | Đưa `scripts/generate_checkin_history.py` vào bước seed (theo Q3); công tắc "Dùng lịch sử mô phỏng" gửi `include_simulated` (backend đã hỗ trợ, `backend/routes/admin.py:83,91`); 409 → màn trống có hướng dẫn | `docker-compose.yml` (catalog-seed), `admin_forecast_screen.dart` | Huấn luyện ra MAE/RMSE; biểu đồ 24 giờ nhãn "Mô phỏng" |
| T14 (dữ liệu) | Migration đánh dấu event PENDING mồ côi tạo trước hàng đợi job là `FAILED` kèm lý do | `database/migrations/` | Độ sâu hàng đợi về 0 |
| V2-22 | Người dùng mới **bắt buộc thêm xe** trước khi vào app (router chuyển tới Garage khi chưa có xe); màn Đặt lịch khi chưa có xe hiện hướng dẫn + nút "Thêm xe" thay cho "FormatException" | `lib/router.dart`, `booking_screen.dart:156,288,797` | Widget test tài khoản mới; thử đăng ký trên máy ảo |
| V2-20 | `docker compose up -d --build` chạy được service `web`: ghim ảnh Flutter đúng phiên bản CI (3.47.6) trong `Dockerfile.web` | `Dockerfile.web:2,5` | Build `web` từ máy sạch |
| G2 (mở rộng theo V2-28) | Nút "Sạc ngay" đang là chuỗi cố định `'Sạc ngay: rời lúc, cần %'` – điền giờ rời và % pin thật, không cắt chữ | `station_detail_screen.dart:130` | Widget test nhãn có giá trị |

---

## 5. Giai đoạn 2 – Số liệu đúng (3–4 phiên)

| Mã | Việc | File chính |
|---|---|---|
| N1 + V2-33 | `GET /requests/{id}/schedule` trả số theo trạng thái: `DONE` lấy số thực tế từ `charging_session`; `CANCELLED/NO_SHOW/FAILED` → `schedule_active = false`, các ô dự kiến `null`. Không trộn số kế hoạch (run cũ) với số thực tế; bỏ câu kỹ thuật "API chưa trả về slot sạc". Lịch tại trạm và đỉnh công suất trong Báo cáo tháng lọc cùng quy tắc, trả thêm `port_code` | `backend/routes/requests.py:807`, `backend/routes/host.py:359`, `backend/host_report.py:166`, `schedule_result_screen.dart:302`, `host_schedule_screen.dart` |
| V2-07 | Hủy request nhả cả slot đang diễn ra (chưa cấp điện cho xe đã hủy) | `backend/routes/request_actions.py:94` |
| V2-02 | Năng lượng / tiền / SOC của phiên tính từ lúc check-in theo Q6 (bỏ `floor_slot(since)`), áp cho `energy_kwh`, `cost_energy_vnd`, `soc_end`, báo cáo chủ trạm | `backend/sessions.py:176-208` |
| V2-09 | Hộp thoại "Báo đến trễ" cảnh báo khi lịch đang có cam kết kWh: báo trễ sẽ bỏ cam kết | `sessions_screen.dart:140-150` |
| V2-05 | Đã xử lý ở app (không còn hiện số âm). Giữ nguyên định nghĩa mốc "Sạc ngay" theo `GLOSSARY.md`; chỉ thêm test để không tái phát | `schedule_result_screen.dart:673-684` |

**Kiểm chứng:** test backend cho 3 trạng thái × 3 API; test năng lượng phiên khi check-in giữa slot; thử lại #10, #11, #12 trên máy ảo.

---

## 6. Giai đoạn 3 – Thuật toán xếp lịch đúng và ổn định (9–12 phiên)

Trước khi sửa: dựng **bộ test hồi quy thuật toán** trong `ai_engine/tests/` gồm (1) vét cạn bài nhỏ (1–2 trạm, 1–4 cổng, 2–3 xe, 8 slot) so với lời giải tối ưu thật, (2) quan hệ biến đổi (kéo dài giờ rời, thêm cổng, giảm nhu cầu không được làm thiếu tăng; đảo thứ tự input không được đổi phân bổ), (3) tất định (cùng input, cùng lịch). Bộ test này phải đỏ với code hiện tại ở đúng các ca bạn đã ghi, rồi xanh sau khi sửa.

| Mã | Việc | File chính |
|---|---|---|
| V2-45 | Đường mặc định lỗi `SOLVER_ERROR` vì hai ràng buộc "không thiếu hơn LLF" dùng `EPS_KWH = 1e-6` chặt hơn dung sai của GLOP → dùng dung sai riêng hợp lý cho hai ràng buộc này | `ai_engine/optimizer_milp.py:392-393`, `ai_engine/settings.py:5` |
| V2-35 / V2-42 | LP_MPC và **MASTER_LP (đường mặc định hiện tại)** cố định cổng theo nghiệm LLF (`fix_ports`) mà LLF không xét công suất cổng → gán cổng có xét công suất (hoặc để LP chọn cổng trong các cổng tương thích) rồi mới giải công suất; nhãn OPTIMAL chỉ khi đúng là tối ưu của bài đầy đủ | `optimizer_milp.py:482-520, 718` |
| V2-36 | Bỏ ràng buộc ẩn "tổng thiếu ≤ LLF" khỏi mô hình MILP (chỉ dùng LLF làm nghiệm khởi đầu và so sánh sau khi giải), để mục tiêu bậc 1 đúng là Σ w·thiếu như đặc tả | `optimizer_milp.py:388-393` |
| V2-15 / V2-43 | Công bằng trong nhóm tương đương (max-min theo nhóm cùng priority/trạm/cửa sổ) và tie-break ổn định priority → slack → deadline → arrival → `request_id`, không phụ thuộc thứ tự input | `optimizer_milp.py:213-238, 370` |
| V2-47 | Sau mỗi tầng, so cả chi phí với LLF / nghiệm tốt nhất theo đúng thứ tự mục tiêu; không trả nghiệm bị LLF trội | `optimizer_milp.py:440-465` |
| V2-48 | Cùng input → cùng lịch: thêm giới hạn lặp / seed cố định cho solver, không chỉ dừng theo đồng hồ thực; khi buộc phải dừng theo thời gian thì chọn nghiệm theo quy tắc tất định | `optimizer_milp.py:35`, `_solve_stage` |
| V2-46 | Không âm thầm hạ ngân sách về 2 s khi ≥ 300 request: trả trường ngân sách thực dùng trong phản hồi và ghi vào `optimization_run`; giữ đúng ngân sách ở 10.000 request (không giết worker rồi chạy LLF lại từ đầu) | `ai_engine/schemas.py:363-379`, `ai_engine/settings.py:45-46`, `ai_engine/worker_pool.py` |
| V2-37 | MASTER_LP khi không có xe cần sạc trả trạng thái đúng (không phải FALLBACK với lý do NONE) | `optimizer_milp.py:724` |
| V2-34 + V2-04 | Lời giải thích đúng sự thật: cổng bật/tắt không khớp chính xác nhu cầu thì nói rõ "không thể khớp chính xác bước P_on × 15 phút"; dùng `port_code` (P1) thay mã nội bộ; nêu lý do dời giờ khi cổng bận bởi request khác. Backend gửi `port_code` vào snapshot | `ai_engine/explainer.py:78-79, 133`, `backend/ai_contract.py` |
| T15 | MILP_MPC tự giải được kịch bản qua đêm 50/100 request trong ngân sách hợp lý; **đo lại** toàn bộ benchmark (seed 42, ghi code_version, cấu hình máy); chọn đường mặc định theo số đo (Q5); bảng kết quả trong app định dạng số, cuộn ngang | `optimizer_milp.py`, `ai_engine/scripts/benchmark_real.py`, `admin_benchmark_screen.dart` |

Sau giai đoạn này chạy lại ma trận 9 case (F-5 phải đạt) và ca tính tay 16.5.

---

## 7. Giai đoạn 4 – Lịch ổn định và thông báo đổi lịch (2–3 phiên)

| Mã | Việc | File chính |
|---|---|---|
| V2-18 | Gửi cả lịch **tương lai đã công bố** vào `previous_schedule` để mục tiêu ổn định thấy và phạt việc đổi lịch; cùng tie-break ở Giai đoạn 3 → hai xe giống hệt không đổi chỗ qua lại vì sự kiện không liên quan | `backend/ai_contract.py:408-430`, `optimizer_milp.py:295-299` |
| V2-14 | Chỉ ghi version mới và thông báo cho request có lịch thật sự đổi; request không đổi giữ dòng cũ. Đo lại tốc độ phình bảng `schedule` / `run_request` | `backend/ai_contract.py` (`save_schedule_version`) |
| V2-19 | Lý do đổi lịch bằng lời cho mọi mã sự kiện (STATION_LOCKED, STATION_FAULT, STATION_STATUS_CHANGED, PORT_STATUS_CHANGED, SWEEP, USER_STOPPED…); test bao phủ mọi mã phát ra | `backend/schedule_diff.py:21-37` |
| V2-58 | Cảnh báo event DEAD ở màn Giám sát nói đúng tình trạng (request đã có lịch từ job sau thì không báo "chưa được xếp lịch"); có thao tác "Đã xử lý" | `admin_solver_screen.dart:71-96`, `backend/routes/admin_monitoring.py` |

---

## 8. Giai đoạn 5 – Thông báo lỗi, nhãn, định dạng thống nhất (2,5–3 phiên)

| Mã | Việc | File chính |
|---|---|---|
| V2-01 (gốc của T11) | Đăng ký handler `RequestValidationError` ở backend: mọi lỗi 422 theo hợp đồng `{detail: {code, message, details}}` tiếng Việt, không phản chiếu body đầu vào | `backend/main.py` |
| T1, T2, T11, G12 | Câu lỗi/thành công tiếng Việt, không "(HTTP xxx)", không "ms" / "job #"; lỗi trùng giờ cuộn tới và có liên kết; Check-in tắt trước giờ đến; kiểm tra ô số ngay trong hộp thoại quản trị | `lib/data/api.dart:37`, `booking_screen.dart`, `sessions_screen.dart`, `admin_clusters_screen.dart`, `host_*_screen.dart`, `admin_review_screen.dart` |
| T4, T6, G10, G11 | `lib/data/labels.dart` gom nhãn trạng thái / kiểu cổng / loại ngày / khung giá / mô hình; số kiểu vi-VN bằng `vnInt` / `vnDec` / `formatVnd`; thống nhất "Yêu cầu #" và "Phiên sạc #" | `lib/data/labels.dart` (mới), `lib/theme.dart` |
| V2-23 | Bỏ "(arrival)", "(departure)", "xe thật", "trạm thật"; dung lượng pin "18,64 kWh"; form thêm xe có `default_soc_target`; lỗi biển số tự xóa khi đã sửa đúng | `booking_screen.dart:762,797,861`, `garage_screen.dart:342` |
| V2-28 (ngôn ngữ) | "(AI Engine is unavailable)" → câu Việt; thông báo NO_SHOW sau giờ rời không ghi "lịch từ 07:59 đã được nhả"; trang lạ (`/requests`) có trang 404 tiếng Việt thay cho "GoException" | `backend/ai_contract.py:896`, `backend/forecast_pipeline.py:84`, `backend/sessions.py:427`, `lib/router.dart` |

---

## 9. Giai đoạn 6 – Cổng Chủ trạm và Quản trị (5–6 phiên)

| Mã | Việc | File chính |
|---|---|---|
| T13 + V2-31 | Duyệt trạm: hộp thoại xác nhận; **chặn duyệt** trạm 0 kW hoặc chưa có cổng ACTIVE; cảnh báo khác tỉnh / trần trạm > trần cụm | `backend/routes/admin.py:247-300`, `admin_review_screen.dart:75` |
| T10 | Lưới cổng × slot 15 phút; hiện P1, P2; nhớ trạm đang chọn | `host_schedule_screen.dart`, `lib/widgets/portal_data.dart` |
| T12 | Chú thích Báo cáo tháng không còn tên cột DB | `backend/host_report.py:147`, `host_report_screen.dart` |
| V2-03 | CSV báo cáo tháng chặn chèn công thức: ô bắt đầu bằng `=`, `+`, `-`, `@` được thêm tiền tố `'` | `backend/host_report.py:225-266` |
| T14 (code) | "Event cũ nhất" kèm ngày; worker nhặt event PENDING mồ côi; cảnh báo event chờ > 1 giờ | `admin_solver_screen.dart:55`, `backend/jobs.py`, `backend/worker.py` |
| T16 | Tìm kiếm + lọc trạm; chọn tọa độ trên bản đồ; trạm mới lên đầu | `host_stations_screen.dart`, `host_ports_screen.dart` |
| V2-17 (phần code) | Trạm chủ trạm tự đăng ký có `source_type` khớp `field_sources` (NHA_VAN_HANH), không mặc định SURVEY | `backend/routes/host.py:151`, migration |
| V2-28 (cổng quản lý) | Nhãn "Cổng" có giá trị; trạm chờ duyệt / chưa có tọa độ không gắn nhãn xanh "Tọa độ: Xác nhận" (`source_badge.dart:17` coi NHA_VAN_HANH là "Xác nhận"); rời màn Biểu giá khi chưa lưu thì hỏi lại | `lib/widgets/source_badge.dart`, `host_stations_screen.dart`, `admin_tariff_screen.dart` |

---

## 10. Giai đoạn 7 – Hiệu năng và mở rộng tải (7–9 phiên, theo Q8)

| Mã | Việc | File chính |
|---|---|---|
| V2-50 | Backend chạy nhiều tiến trình (`--workers` theo số nhân, hoặc nhiều bản sao sau Nginx); pool kết nối DB theo số tiến trình | `backend/Dockerfile:20`, `docker-compose.yml`, `backend/db.py` |
| V2-13 | Đặt lịch trả 202 ngay; kiểm khả thi `/ai/feasibility` chạy nền (hoặc trả kết quả qua `GET /jobs/{id}`) thay vì chờ đồng bộ tới 3 s | `backend/routes/requests.py:451`, `backend/ai_contract.py:32,919-938` |
| V2-49 | Backpressure: quá ngưỡng hàng đợi / outbox thì trả 503 + `Retry-After` trước khi tạo request; app tự thử lại cùng `idempotency_key`; máy chủ dừng việc của client đã ngắt | `backend/routes/requests.py`, `lib/data/api.dart`, `lib/data/job_poller.dart` |
| V2-52 | SSE: chỉ truy vấn khi được đánh thức đúng user, gom truy vấn theo lô, không truy vấn mỗi nhịp heartbeat | `backend/notification_stream.py:198-221` |
| V2-56 | Một `NotificationFeed` dùng chung cho cả app (không mở luồng mới mỗi màn) | `home_screen.dart:30`, `notifications_screen.dart:23`, `lib/data/notification_feed.dart` |
| V2-51 | `GET /stations` có giới hạn / phân trang, trả gọn (danh sách) và chi tiết riêng; cache danh mục có TTL | `backend/routes/requests.py:227` |
| V2-53 | Hủy request và commit lịch khóa theo cùng thứ tự (`charging_request` theo `request_id` trước `schedule`); thử lại khi gặp 40P01; ghi log nguyên nhân thay vì 503 chung | `backend/routes/request_actions.py:73-95`, `backend/ai_contract.py` |
| V2-39, V2-40 | Chỉ mục `vehicle(user_id)` và chỉ mục biểu thức `lower(email)` | migration mới |
| V2-55 | Bản đồ: debounce ô tìm, `ListView.builder`, gom cụm marker / chỉ vẽ trong khung nhìn, tìm không dấu ("hai chau" ra "Hải Châu") | `lib/screens/user/map_screen.dart:205-395` |
| V2-57 | Web: splash trong `index.html`, nén font ở Nginx, CanvasKit và phông đóng gói cục bộ (không phụ thuộc CDN Google) | `web/index.html`, `nginx/default.conf:9`, cấu hình build |
| Đo lại | Chạy lại E2 (phiên đồng thời), E3 (booking burst), E2-02 (SSE), SOAK; ghi số thật kèm cấu hình máy | thư mục kết quả đo |

---

## 11. Giai đoạn 8 – Bảo mật và vận hành (2,5–3 phiên)

| Mã | Việc | File chính |
|---|---|---|
| V2-08, V2-44 | Theo Q10: chỉ tin `X-Forwarded-For` từ địa chỉ proxy cụ thể; giới hạn đăng nhập theo IP phù hợp NAT, giữ chặt theo tài khoản | `docker-compose.yml:75`, `backend/routes/auth.py:113-127` |
| V2-38 | Đổi mật khẩu vô hiệu token cũ (so `iat` với thời điểm đổi mật khẩu lưu trong `app_user`) | `backend/auth.py`, `backend/routes/auth.py`, migration |
| V2-06 | Một chính sách mật khẩu: ≥ 8 ký tự cho cả đăng ký và đổi mật khẩu | `backend/routes/auth.py:59,179`, app |
| V2-11 | Tắt `/docs`, `/openapi.json` khi `ENV=production` | `backend/main.py:38` |
| V2-29 | Theo Q9: CSP, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, `server_tokens off` ở Nginx | `nginx/default.conf` |
| V2-41 | Container `backend` và `worker` chạy bằng user thường | `backend/Dockerfile` |
| V2-16 | CHECK `station_power_kw ≥ 0`, `grid_limit_kw > 0`, `slot_start` căn 15 phút | migration mới |
| V2-10 | Xóa 5 import thừa và biến không dùng; tách các hàm quá phức tạp khi đụng tới ở Giai đoạn 3 | `backend/jobs.py:25`, `notification_stream.py:24`, `routes/admin_benchmark.py:23`, `routes/auth.py:5`, `routes/request_actions.py:6`, `ai_engine/baselines.py:472` |
| V2-30 | `demo.ps1` vẫn dùng font thiết kế (đóng gói font vào assets thay vì tắt font khi DEMO_OFFLINE) | `lib/theme.dart:51`, `scripts/demo.ps1`, `pubspec.yaml` |
| V2-12 | README cập nhật số test đo thật sau Giai đoạn 10 | `README.md:212-214` |

---

## 12. Giai đoạn 9 – Giao diện nhẹ và trợ năng (2,5–3 phiên)

| Mã | Việc | File chính |
|---|---|---|
| T3, T5, T7 | Không hiện lại màn giới thiệu khi đã đăng nhập; back đúng màn trước; thông báo chưa đọc nổi bật | `lib/router.dart`, `walk_in_screen.dart`, `notifications_screen.dart` |
| G1, G3–G9, G13 | Các lỗi hiển thị trong PDF | xem PDF mục 4.4 |
| V2-24 | Trợ năng: ô nhập có nhãn trong cây semantics (`InputDecoration.labelText` hoặc `Semantics`), hộp thoại "Đăng ký xe mới" có semantics, phím Tab chuyển ô | `login_screen.dart:186-250`, `garage_screen.dart` |
| V2-28 (còn lại) | Cổng sắp theo số (P1, P2, …, P10) thay vì theo chữ; SnackBar không che nút hành động cuối trang | `backend/booking_validation.py:265`, `backend/routes/requests.py:326`, `lib/widgets/common.dart` |
| V2-27 | Hộp thoại kính mờ trong suốt: chưa tái hiện trên Android (nền đục); kiểm lại trên web, nếu đúng thì đặt nền đục cho mọi hộp thoại | `lib/theme.dart`, `lib/widgets/glass.dart` |

Mỗi mục kiểm trên 3 khổ: điện thoại 360 dp, cổng quản lý hẹp, cổng quản lý rộng.

---

## 13. Giai đoạn 10 – Dữ liệu trạm, test còn thiếu, web máy tính (3–4 phiên)

- **Dữ liệu trạm (Q4):** T8 / V2-17 (trần trạm = tổng danh định cổng, có trạm > 1.000 kW vượt giới hạn API sửa trạm) và 6 trạm khác tỉnh trong cụm Đà Nẵng. Lập bảng đề xuất (cũ → mới, nguồn) để duyệt, nạp bằng script seed.
- **Test còn thiếu:** Đăng ký, Đổi mật khẩu (tài khoản test mới); gửi thật Tạo cụm, Bảo trì / Ngừng cả trạm, Gỡ duyệt, Từ chối trạm, Hoàn tất sạc; phân quyền chéo bằng pytest.
- **Web máy tính:** bạn tự đăng nhập trong khung trình duyệt của app (mật khẩu không đi qua chat), sau đó tôi test 3 vai trò, gồm kiểm lại V2-27.
- Chạy lại toàn bộ `scripts/test.sh` + `flutter test`; cập nhật README (V2-12); lập báo cáo đánh giá v2 để so trước/sau.

---

## 14. Cách làm cho mỗi giai đoạn

- **Không thêm comment vào code** (Dart, Python, SQL migration, test). Comment đã có giữ nguyên. Lý do ghi trong commit message và mô tả PR.
- Nhánh theo Q11, commit nhỏ theo mã lỗi.
- Không commit `pubspec.lock` (gói bị hạ), `.env*`, `.env.demo-passwords`. Commit message không có dòng ghi công AI (hook của repo chặn).
- Mỗi lỗi: test tái hiện → sửa → test xanh → thử trên máy ảo (và web từ Giai đoạn 10).
- Hỏi bạn trước khi push / mở PR; bạn tự merge.
- Sau mỗi giai đoạn cập nhật cột "Trạng thái" ở Phụ lục A.

---

## Phụ lục A – Bảng theo dõi

| Mã | Mức | Giai đoạn | Tóm tắt | Trạng thái |
|---|---|---|---|---|
| 0.1–0.4 | – | 0 | Dọn việc đang dở | Chưa làm |
| N1 + V2-33 | Nghiêm trọng | 2 | Số liệu / lịch theo trạng thái request | Chưa làm |
| N2 | Nghiêm trọng | 1 | Thẻ xem nhanh trên bản đồ | Chưa làm |
| N3 | Nghiêm trọng | 1 | Sequence seed + lỗi 503 benchmark | Chưa làm |
| N4 + V2-32 | Nghiêm trọng | 1 | Dữ liệu + công tắc mô phỏng cho Dự báo | Chưa làm |
| V2-45 | Cao | 3 | Đường mặc định SOLVER_ERROR → LLF | Chưa làm |
| V2-35 / V2-42 | Cao | 3 | Cố định cổng theo LLF, OPTIMAL sai | Chưa làm |
| V2-46 | Cao | 3 | Ngân sách bị chặn ngầm 2 s, không tôn trọng ở 10k | Chưa làm |
| V2-15 / V2-43 | Cao | 3 | Công bằng / tie-break | Chưa làm |
| V2-18 | Cao | 4 | Lịch lật qua lại, spam thông báo | Chưa làm |
| V2-02 | Cao | 2 | Năng lượng / tiền tính từ đầu slot | Chờ Q6 |
| V2-20 | Cao | 1 | Build service `web` thất bại | Chưa làm |
| V2-13 | Cao | 7 | Kiểm khả thi đồng bộ khi đặt lịch | Chưa làm |
| V2-49 | Cao | 7 | Không có backpressure | Chờ Q8 |
| V2-50 | Cao | 7 | Backend 1 tiến trình | Chờ Q8 |
| V2-36 | Trung bình | 3 | Ràng buộc ẩn "thiếu ≤ LLF" | Chưa làm |
| V2-47 | Trung bình | 3 | Không so chi phí với LLF | Chưa làm |
| V2-48 | Trung bình | 3 | Cùng input khác lịch | Chưa làm |
| V2-34 + V2-04 | Trung bình | 3 | Lời giải thích sai / dùng mã cổng nội bộ | Chưa làm |
| T15 | Trung bình | 3 | MILP_MPC tự giải được, đo lại benchmark | Chờ Q5 |
| V2-14 | Trung bình | 4 | Ghi version mới cho mọi request | Chờ Q7 |
| V2-01 | Trung bình | 5 | Lỗi 422 không theo hợp đồng | Chưa làm |
| V2-22 | Trung bình | 1 | Người dùng mới không bị bắt thêm xe | Chưa làm |
| V2-26 (+ T9) | Trung bình | 1 | Benchmark Lab lệch phạm vi | Chưa làm |
| V2-03 | Trung bình | 6 | CSV chèn công thức | Chưa làm |
| V2-31 (+ T13) | Trung bình | 6 | Duyệt được trạm 0 kW / không cổng | Chưa làm |
| V2-51, V2-52, V2-53 | Trung bình | 7 | /stations không phân trang, SSE, deadlock | Chưa làm |
| V2-40, V2-55 | Trung bình | 7 | Đăng nhập quét bảng, bản đồ đơ | Chưa làm |
| V2-44 | Trung bình | 8 | Khóa nhầm người dùng sau NAT | Chờ Q10 |
| T1–T8, T10–T14, T16 | Trung bình | 2, 5, 6, 9, 10 | Xem PDF | Chưa làm |
| V2-07, V2-09 | Thấp | 2 | Slot đang chạy của request hủy, cảnh báo báo trễ | Chưa làm |
| V2-19, V2-58 | Thấp | 4 | Lý do đổi lịch lộ mã, cảnh báo DEAD | Chưa làm |
| V2-23, V2-28 | Thấp | 5, 6, 9 | Ngôn ngữ / hiển thị | Chưa làm |
| V2-37 | Thấp | 3 | MASTER_LP FALLBACK lý do NONE | Chưa làm |
| V2-06, V2-08, V2-10, V2-11, V2-16, V2-29, V2-30, V2-38, V2-41 | Thấp | 8 | Bảo mật, vận hành, mã sạch | Chưa làm |
| V2-39, V2-56, V2-57 | Thấp | 7 | Chỉ mục, luồng thông báo, tải web | Chưa làm |
| V2-24, V2-27 | Thấp | 9 | Trợ năng, hộp thoại | Chưa làm |
| V2-12 | Thấp | 8 | README số test cũ | Chưa làm |
| G1–G13 | Nhẹ | 1, 5, 9 | Xem PDF | Chưa làm |
| T8 + V2-17, cụm sai tỉnh | – | 6, 10 | Dữ liệu trạm | Chờ Q4 |
| V2-05 | – | 2 | Đã xử lý ở app, chỉ thêm test | – |
| V2-21, V2-25, V2-54 | – | – | Đã sửa | Đã xong |

---

## Phụ lục B – Kết quả kiểm chứng `PHAT_HIEN.md` (13/12/2026)

Kiểm trên code hiện tại (nhánh `feature/mobile-map-nav-location`, commit `98b307d`, mới hơn mốc chấm `d6ef2a3`) và DB local, bằng đọc mã, truy vấn DB và gọi API. Thư mục `evidence/` không có trên máy này, nên **các số đo tải và các ca phát lại chưa được chạy lại**; với những mục đó tôi xác nhận **nguyên nhân gốc trong code**, số đo sẽ được đo lại sau khi sửa.

| Mã | Kết luận | Căn cứ kiểm |
|---|---|---|
| V2-01 | Đúng | Gọi `POST /api/v1/auth/register` sai dữ liệu → 422 dạng mảng `[{type, loc, msg}]`; `backend/main.py` không có handler `RequestValidationError` |
| V2-02 | Đúng | `backend/sessions.py:176-208` dùng `floor_slot(since)` (docstring ghi chủ đích) |
| V2-03 | Đúng | `backend/host_report.py:225` `_cell` chỉ `str(value)`, không thoát ký tự đầu |
| V2-04 | Đúng | `ai_engine/explainer.py:133` "Cổng {pid}" dùng mã nội bộ |
| V2-05 | Đã xử lý ở app | `schedule_result_screen.dart:673-684` hiện câu "không rẻ hơn sạc ngay" thay cho số âm |
| V2-06 | Đúng | `backend/routes/auth.py:146` (≥ 8) và `:179` (≥ 6) |
| V2-07 | Đúng | `backend/routes/request_actions.py:94` chỉ tắt `slot_start >= CURRENT_TIMESTAMP` |
| V2-08 | Đúng | `docker-compose.yml:75` tin 172.16/12, 192.168/16, 10/8 |
| V2-09 | Đúng | Trigger `clear_commitment_on_edit` (migration 003); hộp thoại "Báo đến trễ" không cảnh báo |
| V2-10 | Đúng (phần import) | 5 import thừa ở đúng các dòng đã ghi; số độ phức tạp chưa đo lại |
| V2-11 | Đúng | `GET /docs` → 200; `FastAPI(...)` không tắt docs theo môi trường |
| V2-12 | Đúng | README ghi 318 / 208 / 197; số thật đo lại ở Giai đoạn 10 |
| V2-13 | Đúng (nguyên nhân) | `requests.py:451` gọi `check_booking_feasibility` đồng bộ, timeout 3 s (`ai_contract.py:32`) |
| V2-14 | Đúng | `save_schedule_version` tắt mọi slot tương lai của cụm rồi ghi lại, không so thay đổi |
| V2-15 | Đúng (nguyên nhân) | `optimizer_milp.py:236-238` một biến sàn theo priority cho cả cụm, không tie-break `request_id` |
| V2-16 | Đúng | DB không có CHECK cho `station_power_kw`, `grid_limit_kw`, căn slot 15 phút |
| V2-17 | Đúng | Trạm #911 do chủ trạm tạo có `source_type = SURVEY` (mặc định cột); trần = tổng cổng như T8 |
| V2-18 | Đúng | `ai_contract.py:408-430` chỉ gửi slot `<= now` |
| V2-19 | Đúng | `schedule_diff.py:21-37` thiếu STATION_LOCKED, STATION_FAULT, SWEEP… → "sự kiện X" |
| V2-20 | Đúng (cấu hình) | `Dockerfile.web` ghim ảnh theo digest + `--enforce-lockfile`, CI dùng 3.47.6; chưa build lại (ảnh 1,5 GB) |
| V2-21 | Đã sửa | Ghi xe / hồ sơ / mật khẩu đi qua `_writeJson` có `Content-Type` (PR #84, #85) |
| V2-22 | Đúng | `booking_screen.dart:156` ném `FormatException`; router không bắt thêm xe |
| V2-23 | Đúng | `booking_screen.dart:861` "Giờ đến (arrival)", `:762`, `:797` "trạm thật / xe thật"; `garage_screen.dart:342` số thô; form thêm xe không có `default_soc_target` |
| V2-24 | Đúng | `login_screen.dart`: nhãn là `Text` riêng, `TextField` không có nhãn |
| V2-25 | Đã sửa | `lib/data/idempotency.dart` dùng `nextInt(256)` |
| V2-26 | Đúng | Trùng T9; 6 kịch bản 100–10.000 "Chỉ có mô tả · không chạy được". Ý "bấm không gửi" chưa tái hiện (13/12 có gửi và nhận 422) |
| V2-27 | Chưa tái hiện | Trên Android hộp thoại nền đục (ảnh hủy yêu cầu #12); kiểm lại trên web |
| V2-28 | Đúng | Nút "Sạc ngay" là chuỗi cố định (`station_detail_screen.dart:130`); cổng sắp `ORDER BY port_code` theo chữ; "AI Engine is unavailable" (`ai_contract.py:896`); router không có trang lỗi; `source_badge.dart:17`; thông báo NO_SHOW (`sessions.py:427`); Biểu giá không hỏi khi rời. Các ý còn lại trùng T3, T8, T10, T11, T16, G9 |
| V2-29 | Đúng | Token lưu qua SharedPreferences (= `localStorage` trên web); `nginx/default.conf` không có header bảo mật |
| V2-30 | Đúng | `lib/theme.dart:51` tắt font khi `DEMO_OFFLINE` |
| V2-31 | Đúng | `backend/routes/admin.py` khi duyệt chỉ chặn thiếu tọa độ |
| V2-32 | Đúng | Trùng N4; `sessions.py` luôn `is_simulated = TRUE`; app không gửi `include_simulated` |
| V2-33 | Đúng | Trùng N1 |
| V2-34 | Đúng | `explainer.py:78-79` câu "chỉ có N slot có thể sạc" |
| V2-35 | Đúng (nguyên nhân) | `fix_ports` theo LLF ở `optimizer_milp.py:495` (LP_MPC) và `:718` (**MASTER_LP – đường mặc định hiện tại**, `solve()` dòng 782) |
| V2-36 | Đúng | `optimizer_milp.py:392-393` |
| V2-37 | Đúng | `optimizer_milp.py:724` `keep_seed(FallbackReason.NONE)` |
| V2-38 | Đúng | `backend/auth.py:96` chỉ kiểm `iat` không ở tương lai |
| V2-39 | Đúng | DB không có chỉ mục `vehicle(user_id)` (chỉ có chỉ mục một phần cho xe mặc định) |
| V2-40 | Đúng | DB chỉ có UNIQUE `email`; truy vấn `lower(email)` ở `auth.py:193, 267` |
| V2-41 | Đúng | `backend/Dockerfile` không có `USER` (AI Engine có `USER 10001`) |
| V2-42 | Đúng (nguyên nhân) | Cùng nguyên nhân V2-35 / V2-36; chưa chạy lại 4.800 lời giải |
| V2-43 | Đúng (nguyên nhân) | Không có tie-break `request_id` trong mô hình |
| V2-44 | Đúng | `auth.py:113` `FixedWindowLimiter(100)` trong bộ nhớ từng tiến trình |
| V2-45 | Đúng (nguyên nhân) | `EPS_KWH = 1e-6` (`settings.py:5`) dùng ở `optimizer_milp.py:392-393`; đường mặc định nay là MASTER_LP nên cần đo lại tỷ lệ SOLVER_ERROR |
| V2-46 | Đúng | `schemas.py:365-379` hạ ngân sách về `LARGE_SCENARIO_TIME_BUDGET_MS = 2000` khi ≥ 300 request |
| V2-47 | Đúng | `optimizer_milp.py:450-462` chỉ so thiếu điện / cam kết với seed, không so chi phí |
| V2-48 | Đúng (nguyên nhân) | Dừng theo `SetTimeLimit` đồng hồ thực (`optimizer_milp.py:35`) |
| V2-49 | Đúng | `POST /requests` không có giới hạn hàng đợi, không 429/503 |
| V2-50 | Đúng | `backend/Dockerfile:20` uvicorn một tiến trình |
| V2-51 | Đúng | `requests.py:227` không phân trang / giới hạn số trạm (chỉ lọc bán kính 25 km) |
| V2-52 | Đúng (nguyên nhân) | `notification_stream.py` gọi `_fetch_after` mỗi vòng heartbeat |
| V2-53 | Đúng (nguyên nhân) | Hủy khóa `charging_request` rồi `schedule`; worker ghi `schedule` rồi `run_request` (FK) – thứ tự ngược; chưa tái hiện deadlock |
| V2-54 | Đã sửa | `test_seed_constraints.py:254-260` chọn giờ đến trong 06–18 |
| V2-55 | Đúng | `map_screen.dart:257` `setState` mỗi phím; danh sách dựng bằng vòng `for` trong `Column`; vẽ đủ marker |
| V2-56 | Đúng một phần | Hai màn mỗi màn một `NotificationFeed`; lỗi abort lọt ra console đã sửa ở commit `882bdc0` |
| V2-57 | Đúng | `web/index.html` không có splash; `gzip_types` thiếu font; phần CDN kiểm lại theo cấu hình build |
| V2-58 | Đúng | `admin_solver_screen.dart:96` câu cố định "chưa được xếp lịch" |
