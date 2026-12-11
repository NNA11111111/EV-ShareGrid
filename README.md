# EV ShareGrid

EV ShareGrid là nguyên mẫu điều phối sạc xe điện tại Đà Nẵng cho Smart Campus 2026 – ISSCEI. Hệ thống xếp lịch sạc theo cửa sổ đỗ xe, công suất cổng, trần công suất cụm và biểu giá.

Lĩnh vực dự thi là **b) Năng lượng xanh & Giao thông thông minh**. Việc điều phối giờ sạc giúp đánh giá khả năng giảm đỉnh tải và tận dụng khung giờ giá thấp hơn trên hạ tầng hiện có. Ràng buộc công suất chỉ gồm trần cố định của trạm và cụm. Điện mặt trời, tải thiết yếu và thời tiết nằm ngoài phạm vi.

## Trạng thái tích hợp

| Thành phần | Trạng thái hiện tại |
|---|---|
| Flutter | Mọi màn USER, HOST, ADMIN đều gọi API; không còn file dữ liệu mẫu trong `lib/`. Màn dự báo của ADMIN đọc dự báo đã lưu, có nút huấn luyện lại, hiện MAE/RMSE và nhãn REAL/SIMULATED. Phần mô phỏng, ước tính và chưa làm được liệt kê ở mục [Tính năng thật và mô phỏng](#tính-năng-thật-và-mô-phỏng). |
| Backend FastAPI | JWT và phân quyền USER/HOST/ADMIN. `POST /api/v1/requests` ghi request, `outbox_event` và job tối ưu của cụm trong cùng một transaction, rồi trả **202** `{request_id, job_id, status: "QUEUED", feasibility}`. App poll `GET /api/v1/jobs/{job_id}` tới khi job `COMPLETED`, sau đó đọc lịch ở `GET /api/v1/requests/{id}/schedule`. Gửi lại cùng `idempotency_key` và cùng nội dung trả lại đúng phản hồi đầu. Cùng khóa nhưng nội dung khác trả 422 `IDEMPOTENCY_KEY_REUSED`. Khung sạc vượt cửa sổ tối ưu 24 giờ trả 422. Lỗi nghiệp vụ mới có dạng `{"detail": {"code", "message", "details", "suggestions"}}`. CORS mặc định cho hai domain Firebase của dự án, localhost và 127.0.0.1. Dùng `CORS_ORIGINS` cho domain riêng và `CORS_ORIGIN_REGEX` cho mẫu origin bổ sung. |
| Worker | Service `worker` (`python -m backend.worker`) dùng bảng `optimization_job` làm hàng đợi, không dùng Kafka. Worker nhận job bằng `FOR UPDATE SKIP LOCKED` với lease và fencing token, gọi AI Engine rồi commit lịch version mới. Event lỗi được thử lại theo backoff. Mỗi phút worker chạy bảo trì: simulator ghi kWh ước tính của phiên đang mở (`is_simulated`), rồi đóng request DONE, NO_SHOW hoặc hết hạn. Mỗi slot 15 phút worker xếp một job `PERIODIC` cho cụm còn request hoạt động. |
| AI Engine FastAPI | Worker gửi snapshot cụm qua `/ai/optimize`, chạy trong pool tiến trình nạp sẵn OR-Tools. Đường mặc định: `LP_MPC` cố định cổng theo LLF rồi giải công suất (GLOP, hoặc SCIP khi cần khối sạc liền). Cụm trên 250 request dùng `MASTER_LP`: chia trần cụm thành ngân sách từng trạm, giải các trạm song song. LLF xét giá điện là nghiệm khởi đầu và đường dự phòng. Danh mục thuật toán: `MILP_MPC`, `LP_MPC`, `MASTER_LP`, `LLF`, `FCFS`, `EDF`, `EQUAL_SHARE`, `ASAP`. `solve_ms` là thời gian thực, `stage_ms` tách từng giai đoạn. Khi đặt lịch, backend gọi `/ai/feasibility` (chờ tối đa 3 giây, lỗi thì bỏ qua) để ước lượng phần xe mới nhận được từ công suất dư và 2–3 phương án khác; request CONFIRMED mang `committed_kwh` để solver ưu tiên giữ cam kết. Dự báo lượt check-in qua `/ai/forecast` và `/ai/forecast/train` (Hourly Mean, Random Forest, XGBoost; MAE/RMSE). [Ca kiểm chuẩn Trang 20](ai_engine/samples/page20_input.json) trả `MILP_MPC / OPTIMAL`, chi phí 5.500 đ, thiếu điện 0 kWh. |
| PostgreSQL/PostGIS | [Schema](database/schema_19_tables.sql) gồm 20 bảng: 19 bảng gốc và `audit_log`. Runner migration tạo thêm bảng hạ tầng `schema_migrations`. Thông báo mới phát `pg_notify` để đẩy qua SSE `GET /api/v1/notifications/stream`. |
| Admin Benchmark | `GET /api/v1/admin/benchmark` đọc bảng `benchmark_result`. `POST /api/v1/admin/benchmark/run` chạy kịch bản có `runnable = true` rồi lưu kết quả thật của AI kèm `code_version` và nhãn mô phỏng. Khi bảng còn rỗng, backend trả [báo cáo benchmark](ai_engine/benchmark_real.json) (mount chỉ đọc) với `source = benchmark_real.json`. |

Khi worker tối ưu của AI Engine hết hạn, AI Engine dừng worker đó nếu còn chạy và thử LLF trong tiến trình phục vụ API. Nếu lịch qua kiểm tra, API trả `FALLBACK` kèm `TIME_BUDGET_EXHAUSTED`. Trường hợp này chỉ trả `ERROR` nếu LLF thất bại hoặc lịch không qua kiểm tra. [Hành vi của AI Engine](ai_engine/README.md#gọi-api-bằng-curl-bash)

```mermaid
flowchart LR
    U["Flutter Web / Mobile"] -->|"JWT, REST, SSE"| B["Backend FastAPI · 8000"]
    B <-->|"Request, outbox, job QUEUED, lịch 15 phút"| D[("PostgreSQL / PostGIS · 20 bảng")]
    W["Worker · SKIP LOCKED"] <-->|"Claim job, commit lịch version mới"| D
    W -->|"POST /ai/optimize · snapshot cụm"| A["AI Engine FastAPI · 8001"]
    A -->|"Lịch, KPI, trạng thái solver"| W
    D -->|"pg_notify → SSE thông báo"| B
    R["benchmark_real.json"] -->|"Mount chỉ đọc"| B
```

### Tính năng thật và mô phỏng

Cột "Thật" nghĩa là màn hình đọc và ghi dữ liệu qua API vào PostgreSQL. Cột "Mô phỏng / ước tính" là phần giao diện gắn nhãn **Mô phỏng**, **Ước tính** hoặc **Thử nghiệm**.

| Vai trò | Thật | Mô phỏng / ước tính | Chưa có |
|---|---|---|---|
| USER | Đăng nhập email, garage (biển số chuẩn hóa), bản đồ lọc loại xe/đầu nối/giờ mở/khoảng cách, chi tiết trạm và biểu giá cụm, đặt lịch 202 + polling job, gợi ý giờ/trạm khi 422, kết quả lịch (trạng thái solver, cổng, Gantt 15 phút, shortfall, chi phí, tiết kiệm so với Sạc ngay, version), xác nhận lịch kèm cam kết năng lượng, hủy và đặt lại, thông báo SSE (rơi về polling) có diff lịch cũ → mới, sạc không đặt trước bằng mã trạm | Tiến độ phiên sạc (kWh và % pin do simulator tính), các nút Check-in / Báo trễ / Dừng / Hoàn tất (không điều khiển trạm thật), ETA hàng chờ walk-in, khoảng cách tính từ trung tâm Đà Nẵng | Đăng nhập Google, quét QR, GPS |
| HOST | Đăng ký và sửa trạm (chờ ADMIN duyệt), quản lý cổng, bảo trì cổng hoặc cả trạm kèm giờ dự kiến (tái tối ưu cụm), lịch tại trạm, báo cáo tháng và tải CSV | Đỉnh kW trong báo cáo lấy từ lịch, không phải số đo | Phí dịch vụ trong báo cáo (`null` cho tới khi chốt cách tính) |
| ADMIN | Tạo/sửa cụm và trần công suất, duyệt/gỡ duyệt/từ chối/khóa/mở khóa trạm, sửa biểu giá (kiểm tra không hở, không chồng), giám sát `optimization_job` và `optimization_run`, audit log có lọc và phân trang, Benchmark Lab chạy kịch bản và lưu `benchmark_result` | Dữ liệu benchmark là kịch bản mô phỏng; màn Dự báo dùng `HOURLY_MEAN` gắn nhãn Thử nghiệm | Áp giá ngày lễ (`HOLIDAY` lưu được nhưng chưa dùng), 6 kịch bản seed chỉ có mô tả nên chưa chạy được, biểu đồ hàng đợi theo thời gian |

Chưa có phép đo nào cho 10.000 người dùng đồng thời. Không có adapter OCPP, nên hệ thống không gửi lệnh tới trạm thật.

## Deployment

### A. Ubuntu + Nginx + Cloudflare Quick Tunnel

Trên server mới, từ thư mục gốc repo:

```sh
cp .env.example .env
# Điền POSTGRES_PASSWORD, JWT_SECRET và AUTH_PASSWORD_HASHES_JSON theo .env.example.
./scripts/check-env.sh
docker compose up -d --build
docker compose ps -a
```

Stack gồm `postgres`, `ai-engine`, `catalog-seed` (áp migration rồi nạp catalog, thoát mã 0), `backend`, `worker` và `web`. Nếu thiếu `worker`, đặt lịch vẫn nhận 202 nhưng job đứng ở `QUEUED`. Chạy nhiều bản worker bằng `docker compose up -d --scale worker=2`.

File `ai_engine/benchmark_real.json` đã có trong Git và được backend mount chỉ đọc. Với server đã cấu hình, giữ `.env` hiện tại. Mở `http://localhost` và chạy trên cùng máy Ubuntu (đã cài `cloudflared`):

```sh
cloudflared tunnel --url http://127.0.0.1:80
```

Mở URL HTTPS mà tunnel in ra. Để trống `API_BASE_URL` khi build để trình duyệt gọi `/api/v1/...` cùng origin. Nginx phục vụ Flutter và chuyển nguyên đường dẫn API tới FastAPI. Cổng 8000, 8001 và 5432 chỉ bind vào loopback cho công cụ local.

### B. Firebase Hosting + API_BASE_URL

Triển khai backend qua một origin HTTPS mà trình duyệt truy cập được. Trong GitHub Settings → Secrets and variables → Actions, đặt hai repository variables `FIREBASE_PROJECT_ID` và `API_BASE_URL` (chỉ origin, không thêm `/api`), cùng repository secret `FIREBASE_SERVICE_ACCOUNT`. Hosting site trong `firebase.json` phải thuộc project này. Push vào `main` hoặc chạy workflow **Deploy Firebase Hosting** thủ công. Khi thiếu một trong ba mục cấu hình, workflow ghi thông báo và bỏ qua build/deploy. Nếu URL backend thay đổi, build và deploy lại. Để deploy thủ công:

```sh
flutter pub get
flutter build web --release --dart-define="API_BASE_URL=$API_BASE_URL"
firebase deploy --only hosting --project "$FIREBASE_PROJECT_ID"
```

Đặt hai biến trong shell trước khi chạy. Firebase rewrite các đường dẫn giao diện về `index.html`; các request API đi trực tiếp đến origin HTTPS đã cấu hình.

## Chạy demo cục bộ bằng Docker Compose

Bản chấm chạy **cục bộ trên Windows** với Docker Desktop, Flutter, Chrome và file `.env`. Nginx và Firebase không cần cho bản demo này.

Nếu Python local chưa có [thư viện backend](backend/requirements.txt), cài bằng `python -m pip install -r backend/requirements.txt`. Mở terminal tại thư mục gốc rồi chạy [script tạo môi trường](scripts/make_demo_env.py):

```sh
python scripts/make_demo_env.py
```

Script sinh cấu hình PostgreSQL và JWT, hỏi mật khẩu ẩn rồi ghi hash vào `.env`. Dùng `--generate-passwords` nếu muốn script sinh và in mật khẩu demo một lần. Đổi mật khẩu một tài khoản demo bằng `python scripts/make_demo_env.py --set-password user1@sharegrid.vn` (script sao lưu `.env` cũ ra `.env.bak`). Git bỏ qua `.env`. Giữ `.env` đã dùng để khởi tạo volume PostgreSQL hiện có vì tạo mật khẩu mới trong file không đổi mật khẩu của DB.

Script nạp catalog tạo các tài khoản sau. Dùng mật khẩu đã chọn hoặc do script tạo lúc chuẩn bị `.env`.

| Vai trò | Email demo |
|---|---|
| USER | `user1@sharegrid.vn` |
| HOST | `host1@sharegrid.vn` |
| ADMIN | `admin@sharegrid.vn` |

Nút demo chỉ điền email. Nhập mật khẩu bằng tay trên màn đăng nhập. Trình duyệt khôi phục JWT và xác thực lại qua `/api/v1/auth/me` khi tải lại trang. Đăng xuất hoặc HTTP 401 sẽ xóa phiên đã lưu.

- Chạy `.\scripts\demo.ps1` trong PowerShell và mở [http://localhost:7357](http://localhost:7357) khi Flutter sẵn sàng.
- Script chờ PostgreSQL, AI Engine và backend healthy, kiểm tra worker đang chạy và catalog nạp xong, rồi lấy cổng backend từ Compose.
- Nếu đã build image, dùng `.\scripts\demo.ps1 -SkipBuild`. Nếu cổng Flutter đang bận, dùng `.\scripts\demo.ps1 -Port 7358`.
- Sau `git pull` hoặc khi đổi nhánh, chạy `.\scripts\demo.ps1` để Compose build lại image. Image backend cũ có thể thiếu `/api/v1/requests/me` và làm các màn lịch sạc báo 404.
- Để dừng, nhấn `q` trong terminal Flutter và chạy `.\scripts\demo-stop.ps1`. Dữ liệu PostgreSQL được giữ nguyên.

### Migration trên volume PostgreSQL cũ

`schema_19_tables.sql` (tên file giữ nguyên, nay gồm 20 bảng) chỉ chạy khi volume còn trống. Thay đổi schema về sau nằm trong `database/migrations/NNN_<mô tả>.sql` và được runner `backend/migrations.py` áp tự động: service `catalog-seed` chạy `python -m backend.migrations` trước khi nạp catalog, nên `docker compose up` (hoặc `.\scripts\demo.ps1`) cập nhật volume cũ mà không cần xóa dữ liệu. Runner ghi file đã áp vào bảng `schema_migrations`; chạy lại không đổi gì.

Chạy tay sau khi build lại image: `docker compose run --rm catalog-seed python -m backend.migrations`.

Thêm migration mới: sửa `schema_19_tables.sql` cho DB mới và thêm file kế tiếp trong `database/migrations/`. File không chứa `BEGIN`/`COMMIT` (runner bọc cả lượt trong một transaction) và phải chạy được trên DB đã có sẵn thay đổi (`IF NOT EXISTS`…). Harness test áp migration vào DB mẫu trước khi clone cho từng test.

Từ EV-N06, volume cũ cũng cần [migration 003](database/migrations/003_booking_guarantee.sql): thêm `committed_kwh`, `commit_until`, `hourly_rounding` vào `charging_request` và trigger xóa cam kết khi sửa giờ/SOC. Thiếu migration này thì đặt lịch và tối ưu cụm báo lỗi cột không tồn tại. Runner ở trên tự áp file này như mọi migration khác; chạy lại được nhiều lần.

### Cập nhật biểu giá trên volume PostgreSQL cũ

Schema mới được nạp tự động khi tạo DB trống. Với volume đã có dữ liệu, chạy đoạn SQL sau trong DB `ev_sharegrid` trước khi seed lại.

```sql
BEGIN;
ALTER TABLE tariff_window
  DROP CONSTRAINT IF EXISTS tariff_window_day_type_check,
  ADD CONSTRAINT tariff_window_day_type_check
    CHECK (day_type IN ('WEEKDAY', 'WEEKEND', 'HOLIDAY', 'MON_SAT', 'SUNDAY'));
COMMIT;
```

Sau đó dùng hai lệnh dưới đây nếu chỉ muốn nạp biểu giá. Các khung cũ được giữ làm lịch sử và phục vụ fallback. Để hoàn tác trên DB đã có lịch sử, gỡ các dòng `MON_SAT` và `SUNDAY` của cụm demo 1–4 có `valid_from = '2026-11-01'` và `source_ref` đúng giá trị trong [script seed](scripts/import_catalog.py).

```sh
docker compose build catalog-seed
docker compose run --rm --no-deps catalog-seed python scripts/import_catalog.py --tariffs-only
```

Đăng nhập bằng tài khoản USER để đặt lịch và xem các slot sạc. Đăng nhập bằng ADMIN để xem báo cáo tại `/admin/benchmark`. API đọc lịch trả trạng thái yêu cầu, các slot sạc và, khi đã có kết quả tối ưu, các trường `solver_status`, `algorithm`, `solve_ms` và `explanation`.

## Benchmark thực đo

> **Lưu ý (10/12/2026).** Các bảng trong mục này và mục WEFE đo **phiên bản trước EV-N04/EV-N05** (20/11/2026). Phiên bản đó chưa có LLF xét giá, chưa có `LP_MPC` cố định cổng và `MASTER_LP`, và cụm trên 250 request phải rơi về LLF. Benchmark chính thức mới (EV-N07) **đang chờ dữ liệu cổng mới**: catalog hiện chỉ có 97 cổng cho 15 trạm `ACTIVE` (niêm yết 298) và mọi trạm bị giả định mở 24 giờ. Nhóm đang thu thập lại dữ liệu cổng và giờ mở cửa. Số đo chẩn đoán của EV-N04/EV-N05 trên catalog hiện tại nằm trong [README AI Engine](ai_engine/README.md#llf-xét-giá-điện-ev-n04).

[Báo cáo benchmark](ai_engine/benchmark_real.json) ghi kết quả bản sạc liền mạch với seed 42, dùng CSV tại commit `14cec6f`. Script gọi `POST /ai/benchmark` theo từng cụm với giá cố định 2.000 đ/kWh và TOU EVN hạ áp **1.620 / 2.700 / 4.212 đ/kWh** trước VAT. Đây là các kịch bản mô phỏng nhu cầu sạc. Bảng gộp hai cụm, tính đỉnh từ tổng tải theo slot và cộng `solve_ms` của hai lượt đo. Gián đoạn là số lần một yêu cầu bật lại sau khi đã ngừng sạc.

| Request | Giá | Thuật toán thực chạy | Đúng hạn | Thiếu (kWh) | Chi phí (đ) | Đỉnh (kW) | Vượt trần | Gián đoạn | solve_ms |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 100 | TOU EVN | MILP_MPC | 94% | 17,5719 | 8.276.432,26 | 681,0700 | 0 | 0 | 16.278,36 |
| 100 | TOU EVN | LLF | 94% | 17,5719 | 8.276.432,26 | 684,0876 | 0 | 0 | 37,07 |
| 100 | TOU EVN | ASAP | 94% | 17,5719 | 8.276.432,26 | 773,6312 | 0 | 0 | 17,04 |
| 500 | TOU EVN | LLF + MILP_MPC | 72% | 2.549,0329 | 42.256.368,57 | 850,0000 | 0 | 0 | 10.886,23 |
| 500 | TOU EVN | LLF | 73% | 2.549,4269 | 42.306.055,65 | 850,0000 | 0 | 0 | 88,40 |
| 500 | TOU EVN | ASAP | 67% | 4.777,7031 | 36.338.044,38 | 2.220,0000 | 53 | 0 | 86,86 |
| 1.000 | TOU EVN | LLF | 58,6% | 5.187,7256 | 34.125.737,89 | 850,0000 | 0 | 0 | 161,47 |
| 10.000 | Cố định | LLF | 1,59% | 222.733,0836 | 45.260.954,60 | 850,0000 | 0 | 0 | 1.844,59 |
| 10.000 | TOU EVN | LLF | 1,59% | 222.733,0836 | 62.528.486,17 | 850,0000 | 0 | 0 | 1.867,07 |

- **100 request.** Cả hai cụm dùng `MILP_MPC / FEASIBLE`. MILP, LLF và ASAP có cùng chi phí TOU, tỷ lệ đúng hạn và điện thiếu ở độ chính xác hiển thị. Đỉnh MILP thấp hơn LLF **3,0176 kW** và thấp hơn ASAP **92,5612 kW**.
- **500 request.** Ở phiên bản được đo, cụm 1 có 294 request, vượt ngưỡng 250 nên dùng LLF (`THRESHOLD_EXCEEDED`); từ EV-N05 trường hợp này chạy `MASTER_LP`. Cụm 2 có 206 request và trả `MILP_MPC / FEASIBLE`. Phương án gộp có chi phí TOU cao hơn ASAP **16,29%**, đồng thời giảm điện thiếu **2.228,6702 kWh** và tránh **53** lần vượt trần.
- **Thông lượng.** Mốc 1.000 và 10.000 chỉ đo nhóm thuật toán nhanh. Mốc 10.000 mang nhãn `LLF_THROUGHPUT_ONLY`. Đầu vào cần 245.363,5609 kWh trên khả năng cấp 20.400 kWh trong 24 giờ.

Chạy lệnh dưới đây từ thư mục gốc để tái đo với cùng dữ liệu. Thời gian giải và nghiệm khả thi khi hết ngân sách có thể thay đổi theo máy.

```sh
python -m ai_engine.scripts.benchmark_real --dataset-ref 14cec6f
```

## Liên hệ chủ đề WEFE (Smart Campus 2026)

Trong trụ cột **Năng lượng xanh và Giao thông thông minh**, lịch sạc là một phụ tải có thể điều phối. Bảng dùng TOU EVN hạ áp và chỉ so sánh các cụm thực sự chạy `MILP_MPC`. `FCFS` là baseline phục vụ theo thứ tự đến (FIFO).

| Phạm vi | Baseline | Chi phí baseline → MILP (đ) | Giảm chi phí | Đỉnh baseline → MILP (kW) | Giảm đỉnh (kW) |
|---|---|---:|---:|---:|---:|
| 100, cả hai cụm | LLF | 8.276.432,26 → 8.276.432,26 | 0,0000% | 684,0876 → 681,0700 | 3,0176 |
| 100, cả hai cụm | FCFS | 8.276.432,26 → 8.276.432,26 | 0,0000% | 773,6312 → 681,0700 | 92,5612 |
| 500, chỉ cụm 2 | LLF | 16.264.879,65 → 16.215.192,57 | 0,3055% | 350,0000 → 350,0000 | 0,0000 |
| 500, chỉ cụm 2 | FCFS | 14.751.475,22 → 16.215.192,57 | -9,9225% | 350,0000 → 350,0000 | 0,0000 |

Chi phí và đỉnh lấy từ [benchmark_real.json](ai_engine/benchmark_real.json). Mức giảm là `(baseline − MILP) / baseline × 100%` cho chi phí và `đỉnh baseline − đỉnh MILP` cho công suất.

Ở mốc 500, so với FCFS tại cụm 2, MILP giảm điện thiếu **604,6476 kWh** và tăng chi phí tổng **1.463.717,35 đ**.

Đây là kết quả **mô phỏng các yêu cầu sạc sinh từ catalog trạm và mẫu xe khảo sát dùng cho kịch bản Đà Nẵng**. Giảm đỉnh và dời giờ sạc có thể giảm áp lực lên lưới và tạo dư địa phối hợp với nguồn tái tạo. Chưa có dữ liệu phát điện theo giờ hoặc hệ số phát thải xác minh cho kịch bản, nên chưa quy đổi sang CO₂ hay lượng năng lượng tái tạo sử dụng.

## Kiểm thử tự động

### Test Python trong Docker (một lệnh)

Chạy toàn bộ test backend + AI Engine trong container, kèm PostgreSQL/PostGIS thật (`postgis/postgis:15-3.3` áp `database/schema_19_tables.sql` và mọi migration). Chỉ cần Docker, không cài package Python lên máy.

| Hệ điều hành | Lệnh tại thư mục gốc |
|---|---|
| Windows (PowerShell) | `.\scripts\test.ps1` |
| Linux/macOS/Git Bash | `sh scripts/test.sh` |

- Chạy riêng một phần: `sh scripts/test.sh backend backend/tests -q` hoặc `sh scripts/test.sh ai`. Tham số pytest đặt sau tên phần, ví dụ `sh scripts/test.sh backend backend/tests/test_db_harness.py -q`. Khi chỉ truyền `-q` sau `backend`, pytest gom cả `ai_engine/tests`, nên luôn ghi rõ `backend/tests`.
- Harness dùng [docker-compose.test.yml](docker-compose.test.yml): không publish cổng ra host, tên project compose suy từ tên thư mục (`evsg-test-<thư mục>`, ghi đè bằng `EVSG_TEST_PROJECT`), nên nhiều worktree chạy song song được. Dữ liệu DB nằm trên tmpfs và bị xóa khi lệnh kết thúc.
- 9 case kiểm chứng (CLAUDE.md §9) trong [test_verification_cases.py](backend/tests/test_verification_cases.py) gọi AI Engine thật qua service `ai-engine` của harness.
- Test tích hợp DB dùng fixture `pg_database_url` hoặc `db_conn` trong [backend/tests/conftest.py](backend/tests/conftest.py): mỗi test nhận một database sạch clone từ schema, `backend.db.connect()` trỏ vào database đó. Ngoài harness (không có `TEST_DATABASE_URL`), các test này được bỏ qua.
- CI: job `python` trong [pr-check.yml](.github/workflows/pr-check.yml) chạy cùng lệnh `sh scripts/test.sh`.

### Flutter

```sh
flutter pub get
dart format --output=none --set-exit-if-changed lib test
flutter analyze
flutter test
```

Luồng ba vai trò có widget test qua toàn bộ app (router + màn hình, HTTP giả):

| Luồng | File test |
|---|---|
| USER đặt lịch, polling job, 422 có gợi ý, gửi lại cùng khóa | [booking_flow_test.dart](test/booking_flow_test.dart) |
| USER check-in, báo trễ, dừng sạc | [session_lifecycle_test.dart](test/session_lifecycle_test.dart) |
| HOST đăng ký trạm, bảo trì cổng | [portal_flow_test.dart](test/portal_flow_test.dart) |
| HOST sửa trạm, bảo trì cả trạm, báo cáo tháng | [host_portal_test.dart](test/host_portal_test.dart) |
| ADMIN từ chối/khóa/mở khóa trạm, tạo cụm, audit log | [admin_portal_test.dart](test/admin_portal_test.dart) |
| ADMIN sửa biểu giá, USER thấy giá mới | [admin_tariff_editor_test.dart](test/admin_tariff_editor_test.dart) |
| HOST đăng ký trạm → ADMIN duyệt → USER thấy trạm trên bản đồ; gỡ duyệt; trạm thiếu tọa độ không duyệt được | [three_role_flow_test.dart](test/three_role_flow_test.dart) |

### Kết quả chạy ngày 11/12/2026

Chạy trên Windows 11, Docker Desktop, nhánh `feature/tk-32-fe-tests-readme`.

| Thành phần | Lệnh | Kết quả |
|---|---|---:|
| Backend | `sh scripts/test.sh` hoặc `.\scripts\test.ps1` (phần `backend-tests`) | 318 đạt, 1 lỗi |
| AI Engine | `sh scripts/test.sh` hoặc `.\scripts\test.ps1` (phần `ai-tests`) | 208 đạt |
| Flutter | `flutter test` | 197 đạt |

`test_verification_cases.py::test_solver_timeout` đặt ngân sách 1 ms nên phụ thuộc tốc độ máy. Test này đang đỏ và sẽ được sửa ở vòng sau. `dart format` không đổi file nào và `flutter analyze` báo `No issues found!`.

### Lệnh trong README đã chạy thử (11/12/2026)

| Lệnh | Kết quả |
|---|---|
| `python scripts/make_demo_env.py --generate-passwords`, `./scripts/check-env.sh` | Tạo `.env`, kiểm tra đạt |
| `docker compose up -d --build` (các service `postgres ai-engine catalog-seed backend worker`, volume mới) | Đủ service healthy/running, `catalog-seed` thoát mã 0. Chạy kèm file override bỏ cổng cố định vì máy đang chạy một demo khác. |
| Đặt lịch qua API trên stack đó (`POST /requests` → 202, `GET /jobs/{id}` → `COMPLETED`, `GET /requests/{id}/schedule` → `SCHEDULED`) | Đạt. Gửi lại cùng khóa trả cùng `request_id`. |
| `docker compose up -d --scale worker=2` | Hai worker chạy |
| `docker compose run --rm catalog-seed python -m backend.migrations` | "Schema đã cập nhật, không có migration mới." |
| `docker compose run --rm --no-deps catalog-seed python scripts/import_catalog.py --tariffs-only` | Nạp 24 khung biểu giá |
| `sh scripts/test.sh`, `.\scripts\test.ps1`, các lệnh Flutter ở trên | Xem bảng kết quả. Hai script test cho cùng số liệu và thoát mã 1 vì test đỏ đã biết. |
| `flutter build web --release --dart-define=API_BASE_URL=…` | Build xong `build/web` |

Chưa chạy thử: `.\scripts\demo.ps1` và `.\scripts\demo-stop.ps1` (cần cổng cố định 8000/8001/5432 đang bận, mới kiểm cú pháp PowerShell), service `web` (Nginx, cổng 80), `cloudflared`, `firebase deploy` (cần tài khoản Firebase), `python -m ai_engine.scripts.benchmark_real` (bảng benchmark giữ nguyên số đo cũ).

## Giới hạn đã biết và nguồn dữ liệu

- Catalog có **19 mẫu xe** và hai lớp dữ liệu trạm (EV-A02, 11/12/2026), nạp bằng `scripts/import_catalog.py`:
  - **`SURVEY_RAW`** ([trạm](data/catalog/survey_raw_stations.csv), [cổng niêm yết](data/catalog/survey_raw_ports.csv)): 107 trạm khảo sát, ô không có căn cứ để trống. 15 trạm Đợt 1 đã tra lại từng trang nguồn ngày 11/12/2026; mức tin cậy hiện là **niêm yết**, chưa có trạm nào xác nhận tại chỗ hoặc qua nhà vận hành.
  - **`DEMO_SEED`**, mọi dòng `SIMULATED`: (1) [cổng giả định](data/catalog/demo_seed_ports.csv) cho 15 trạm Đợt 1, [phân chủ trạm và duyệt demo](data/catalog/demo_seed_station_overrides.csv), 4 [bãi mẫu](data/catalog/demo_seed_stations.csv) có trong CSV để benchmark dùng (3 bãi giờ hành chính 06:00–22:00, 1 bãi chung cư 24h, trong đó có "Bãi xe Campus mẫu (Mô phỏng)" cho định vị điều phối bãi dùng chung), mỗi dòng có cột `ly_do_gia_dinh`; (2) trạm demo chỉ nạp vào DB và HOST demo `host2`–`host4` trong [`scripts/demo_seed.py`](scripts/demo_seed.py).
  - Một cổng = **một chỗ sạc được một xe cùng lúc**. Nguồn niêm yết chỉ đếm "cổng sạc", chưa cho biết số xe sạc cùng lúc, nên cổng của 15 trạm Đợt 1 là cấu hình `SIMULATED` theo số niêm yết. Ổ cắm thông thường 3,5 kW được giả định là ổ xe máy (`AC_HOME`, bật/tắt 1,0 kW).
  - Catalog CSV có **19 trạm `ACTIVE`** (15 Đợt 1 + 4 bãi mẫu), **478 cổng**, trong đó 244 cổng `AC_HOME` cho xe máy. 15 trạm Đợt 1 có `verified=True` theo nghĩa **ADMIN duyệt cho demo**; độ tin cậy thật nằm ở cột `field_sources`. 92 trạm còn lại `PENDING`, chưa có cổng.
  - `station_power_kw` không suy từ kW một cổng: thiếu số liệu toàn trạm thì bằng tổng kW cổng (nhãn `ASSUMED`), trần cụm vẫn giới hạn. Trạm thiếu giờ mở cửa được giả định 24h (nhãn `ASSUMED`).
  - Nhãn nguồn từng thông số ([migration 340](database/migrations/340_field_sources.sql)): cột `charging_station.field_sources` (ví dụ `{"station_power_kw": "ASSUMED", "open_hours": "NIEM_YET", "ports": "SIMULATED"}`), `port.source_type` (REAL/SURVEY/SIMULATED) và `grid_cluster.grid_limit_source` (`CONFIG`: trần cụm do dự án cấu hình). API trạm trả các nhãn này; web ADMIN (duyệt trạm, cụm) và HOST (trạm, cổng) hiện huy hiệu **Xác nhận / Niêm yết / Giả định / Mô phỏng** và **Cấu hình** cho trần cụm. Trạm HOST tự đăng ký mang nhãn Xác nhận (chủ trạm khai).
  - Dựng lại hai bảng nguồn: `python scripts/build_catalog_sources.py`. Chỉ xuất CSV không nạp DB: `python scripts/import_catalog.py --csv-only`. Ô kiểu ngày trong cột số (lỗi 7.2 → 07/02 khi dán vào Excel) làm import dừng và báo dòng lỗi.
- Tọa độ tham khảo chưa được xác minh thực địa. Cột `qa_notes` trong Excel vẫn giữ ghi chú cũ về tọa độ thiếu và có thể khác dữ liệu hiện tại.
- Cửa sổ tối ưu dài **24 giờ**, gồm 96 slot 15 phút tính từ mốc 15 phút ngay trước hoặc bằng thời điểm lập snapshot. Toàn bộ khung sạc phải nằm trong cửa sổ này. Lịch vượt mốc kết thúc nhận HTTP 422 trước bước ghi yêu cầu.
- Cụm demo **1–4** dùng giả định hạ áp `UP_TO_1KV`. Giá trước VAT từ 01/11/2026 là **1.620 / 2.700 / 4.212 đ/kWh** theo thứ tự thấp điểm, bình thường và cao điểm. Theo giờ Việt Nam, thấp điểm là 00:00–06:00 mỗi ngày. `MON_SAT` (thứ Hai đến thứ Bảy) có cao điểm từ 17:30 đến 22:30, các giờ còn lại là bình thường. `SUNDAY` (Chủ nhật) dùng giá bình thường từ 06:00 đến 24:00. Backend dùng `WEEKDAY` hoặc `WEEKEND` khi thiếu biểu giá EVN có hiệu lực cho ngày cần tính. Cấp điện áp và hợp đồng tại điểm đo cần được xác minh trước khi áp dụng ngoài demo. Theo [EV-A01](docs/EV_A01_xac_minh.md): khung giờ đã đối chiếu bản gốc QĐ 963/QĐ-BCT; đơn giá theo QĐ 2892/QĐ-BCT mới có nguồn báo chí, chưa đối chiếu phụ lục gốc. [Biểu giá đã nạp](data/tariff_window_cleaned.csv) · [Khung giờ của EVN](https://evn.com.vn/d/vi-VN/news/Ap-dung-bieu-gia-ban-le-dien-rieng-cho-sac-xe-dien-60-3557-510231)
- AI Engine mặc định dùng `HOURLY_MEAN` cho cụm có dưới 336 giờ quan sát (14 ngày) hoặc chưa có mô hình đã huấn luyện phù hợp.
- Bảng KPI ở mục Benchmark thực đo lấy từ báo cáo JSON của AI Engine. Kết quả chạy từ Benchmark Lab được lưu riêng trong bảng `benchmark_result`.
- Cụm 3 (Hà Nội) và cụm 4 (TP.HCM) chưa có trạm khảo sát nào đủ điều kiện nhận sạc; trạm đặt được ở hai cụm này là trạm demo `SIMULATED` của `scripts/demo_seed.py`.
- Dự báo đếm **lượt check-in thực tế** (mỗi request một lần theo giờ phiên sạc đầu tiên, giờ trống điền 0). Chưa có MAE/RMSE trên lượt check-in thật; số đo hiện có là trên dữ liệu mô phỏng và mang nhãn SIMULATED.

## Ảnh chụp màn hình

| Màn hình | Ảnh |
|---|---|
| Đăng nhập | Chờ bổ sung |
| Bản đồ trạm sạc | Chờ bổ sung |
| Đặt lịch bằng AI | Chờ bổ sung |
| Admin Benchmark | Chờ bổ sung |

**Video demo** — TODO(demo) thêm URL video sau khi quay.

## Checklist nộp Smart Campus 2026

- [x] Có báo cáo benchmark tái lập, ghi rõ thuật toán thực chạy, fallback và phạm vi so sánh.
- [x] Ghi số lượng test đã chạy và cách chạy demo cục bộ.
- [ ] Đối chiếu biểu mẫu, hạn nộp và trường bắt buộc trên cổng ISSCEI.
- [ ] Chuẩn bị slide, ảnh màn hình và video demo dự phòng.
- [ ] Đối chiếu tọa độ tham khảo ngoài thực địa.

## Tài liệu và quy trình

- [CLAUDE.md](CLAUDE.md) mô tả nghiệp vụ và phạm vi hệ thống.
- [AGENTS.md](AGENTS.md) và [git.md](git.md) mô tả cấu trúc repo và quy ước Git.
- [README của AI Engine](ai_engine/README.md) có hướng dẫn chạy riêng và phân tích benchmark theo cụm.
- [Workflow kiểm tra PR](.github/workflows/pr-check.yml) mô tả các bước kiểm tra tự động.
