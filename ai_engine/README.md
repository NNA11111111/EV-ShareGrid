# EV ShareGrid AI Engine

Service HTTP JSON điều phối sạc theo slot 15 phút và dự báo lượt xe theo giờ. Chạy các lệnh từ thư mục **chứa** `ai_engine/`. Kiểm thử ngoài Docker dùng Python 3.12. Image Docker dùng Python 3.13.

## Cài và chạy

```sh
python -m venv .venv
# Bash: source .venv/bin/activate
# PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install -r ai_engine/requirements.txt
python -m uvicorn ai_engine.main:app --port 8001
```

Swagger ở `http://localhost:8001/docs`. `GET /health` trả phiên bản và danh sách các backend phát hiện được. CORS tắt mặc định. Thời gian JSON dùng múi giờ +07:00.

## Gọi API bằng curl (Bash)

```sh
curl -sS http://localhost:8001/ai/optimize \
  -H 'Content-Type: application/json' -H 'X-Request-ID: demo-001' \
  --data-binary @ai_engine/samples/input_snapshot.json

curl -sS http://localhost:8001/ai/benchmark \
  -H 'Content-Type: application/json' \
  -d '{"scenario_id":"demo","algorithms":["MILP_MPC","LP_MPC","LLF","EDF","FCFS","EQUAL_SHARE","ASAP"],"seed":42,"repeats":2}'

curl -sS http://localhost:8001/ai/forecast \
  -H 'Content-Type: application/json' \
  -d '{"cluster_id":"demo","history":[{"hour_start":"2026-11-18T08:00:00+07:00","arrivals":7}],"horizon_hours":24,"model":"BEST"}'
```

Optimize trả 422 khi payload sai schema. Với payload hợp lệ, đọc `status` trong body HTTP 200. Bộ giải chạy trong pool `SOLVER_PROCESSES` tiến trình (mặc định 2) đã nạp sẵn OR-Tools, nên mỗi lượt không phải khởi động Python và import lại thư viện. Trên máy Windows của nhóm, snapshot 1 xe giảm từ trung vị 716 ms (mở tiến trình mỗi lượt) xuống 72 ms (đo 10/12/2026, 5 lượt). Khi hết hạn `time_budget_ms + 500` ms tính từ lúc handler bắt đầu, service kill đúng worker đó, sinh worker thay thế ở nền, rồi chạy LLF ngay trong tiến trình phục vụ API. Nếu kết quả qua Validator, API trả lịch với `status=FALLBACK`, `algorithm=LLF` và `fallback_reason=TIME_BUDGET_EXHAUSTED`. Trong trường hợp hết hạn, API chỉ trả `ERROR` nếu LLF thất bại hoặc lịch không qua Validator. Khi đó `algorithm=null` và KPI là giá trị giữ chỗ. Trường `fallback_reason` có các giá trị `THRESHOLD_EXCEEDED`, `TIME_BUDGET_EXHAUSTED`, `SEED_NOT_IMPROVED`, `SOLVER_ERROR` và `NONE`. `solve_ms` là tổng thời gian thực AI Engine xử lý lượt gọi, gồm cả thời gian chờ worker và LLF dự phòng. Vì vậy khi hết hạn, `solve_ms` phản ánh đúng khoảng đã chờ, không còn báo vài ms của riêng LLF. `stage_ms` tách từng phần: `normalize`, `solve`, `build`; bên trong MILP có `llf_seed`, `model_build` và `milp_<tầng>` (`shortfall`, `fairness_w…`, `cost`, `peak_stability`); ở tầng API có `worker`, `dispatch`, hoặc `worker_timeout` và `fallback_llf`. Lịch FALLBACK có thêm câu nêu lý do thật trong `explanation` của từng xe. Độ trễ HTTP phía Backend còn thêm mã hóa phản hồi và truyền mạng. Header `X-Request-ID` dùng để đối chiếu với log.

Solver dùng SCIP khi tính liền mạch cần biến nhị phân. GLOP vẫn dùng được với cửa sổ sạc tối đa hai slot, một cổng liên tục có sàn bằng 0, không có tranh cổng và không có bằng chứng phiên sạc nối từ trước. Trường `algorithm` phản ánh solver thực tế. Mỗi yêu cầu có tối đa một cổng và một khối slot cấp điện. Cổng `CONTINUOUS` dùng `min_power_kw` của cổng. Để phân biệt slot bật với công suất 0, mô hình nhị phân dùng sàn số 0,001 kW khi đầu vào khai báo sàn bằng 0, giới hạn theo công suất cho phép. Cổng `ON_OFF_SWITCH` cấp đúng công suất định mức khi bật. Nhu cầu không thể cấp hết được ghi thành điện thiếu.

MPC giữ slot đóng băng đã nhận trong `previous_schedule`; điện năng còn lại phải bao gồm toàn bộ điện của slot đó. Khi `CHARGING` có dòng công suất dương ở slot trước horizon cùng cổng đã khóa, lịch nối từ slot lập được đầu tiên. Nếu snapshot nằm giữa slot và chưa có dòng slot đang chạy, solver bắt đầu từ slot có thể sửa kế tiếp. Chỉ có trạng thái `CHARGING` và cổng khóa thì chưa đủ dữ liệu để kết luận slot trước đang cấp điện. Solver giữ cổng khóa cho xe đang sạc kể cả khi cổng được báo bảo trì, khi đó có thể trả thiếu điện.

### LLF xét giá điện (EV-N04)

LLF chạy hai bước, vẫn giữ mỗi xe một khối sạc liền và quy ước giữ cổng từ lúc khối bắt đầu đến giờ rời:

1. **LLF theo thời gian**: duyệt từng slot; xe đang sạc trước, rồi `priority_weight` giảm dần → slack → deadline → giờ đến → `request_id` (trước đây LLF bỏ qua priority).
2. **Dời khối theo giá** (`stage_ms.llf_price_shift`): lần lượt theo cùng thứ tự, mỗi xe chưa sạc được nhấc khối của mình ra rồi chọn giờ bắt đầu rẻ nhất trong phần công suất trạm/cụm/cổng còn trống. Ứng viên giờ bắt đầu gồm đầu cửa sổ, giờ bắt đầu muộn nhất, các mốc đổi giá, mốc đổi giá trừ độ dài khối, và slot đầu tiên còn công suất phía sau mỗi ứng viên. Xe chỉ đổi khối khi khối mới nạp nhiều điện hơn, hoặc nạp bằng mà rẻ hơn. Vì vậy LLF mới **không bao giờ thiếu điện hơn** bước 1 và chỉ lùi giờ khi vẫn kịp giờ rời. Tối đa 3 lượt quét, dừng ở 80% ngân sách thời gian.

Xếp thẳng từng xe vào giờ rẻ nhất mà không qua bước 1 có thể làm tăng thiếu điện: xe xếp trước chiếm giờ rẻ mà xe đến muộn chỉ có đúng khung đó. Thiết kế hai bước tránh được trường hợp này (có test ngẫu nhiên 8 seed trong `tests/test_price_aware_llf.py`).

Số đo ngày 10/12/2026 trên laptop Intel Core i5-13420H, 16 GB RAM, Windows 11, Python 3.12. Dữ liệu CSV ở `0a8d419`, biểu giá TOU từ `data/tariff_window_cleaned.csv`, mỗi cụm một snapshot, `solve_ms` là trung vị 3 lượt của riêng bước giải. "LLF cũ" là code `develop` tại `0a8d419`. Kịch bản qua đêm là dữ liệu tổng hợp: catalog cụm 1 thật, 50 xe về 17:00–21:00, rời 05:30–08:00 hôm sau, 8–40 kWh, seed 42.

| Kịch bản | Chi phí LLF cũ (đ) | Chi phí LLF mới (đ) | Giảm | Thiếu cũ → mới (kWh) | Vượt trần | Gián đoạn | Giải cũ → mới (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Qua đêm 50 xe, cụm 1 | 5.024.196 | 2.018.407 | 59,83% | 88,660 → 88,660 | 0 | 0 | 4 → 17 |
| 100 request, cụm 1 | 5.108.003 | 3.959.222 | 22,49% | 0,797 → 0,797 | 0 | 0 | 6 → 9 |
| 100 request, cụm 2 | 3.168.430 | 2.413.418 | 23,83% | 16,775 → 16,775 | 0 | 0 | 4 → 7 |
| 500 request, cụm 1 | 26.041.176 | 23.111.391 | 11,25% | 1.066,565 → 1.066,565 | 0 | 0 | 43 → 52 |
| 500 request, cụm 2 | 16.264.880 | 15.260.439 | 6,18% | 1.482,862 → 1.482,468 | 0 | 0 | 24 → 28 |
| 1.000 request, cụm 1 | 20.778.413 | 18.932.907 | 8,88% | 2.767,397 → 2.767,069 | 0 | 0 | 90 → 129 |
| 1.000 request, cụm 2 | 13.347.325 | 12.230.250 | 8,37% | 2.420,328 → 2.420,150 | 0 | 0 | 46 → 85 |
| 10.000 request, cụm 1 | 37.034.232 | 37.034.811 | 0,00% | 130.981,135 → 130.980,778 | 0 | 0 | 761 → 1.222 |
| 10.000 request, cụm 2 | 25.494.254 | 25.494.254 | 0,00% | 91.751,948 → 91.751,948 | 0 | 0 | 500 → 847 |

Ở mốc 10.000 cụm đã quá tải (trần cụm bị dùng hết gần như mọi slot) nên không còn chỗ để dời khối; chi phí giữ nguyên, thiếu điện giảm nhẹ vì bước 2 xếp thêm vài xe vào phần công suất còn sót.

### Chẩn đoán MILP và gộp thời gian (EV-N04)

Đo bằng `stage_ms` trên kịch bản 100 request (TOU, ngân sách 10 s): tầng `milp_cost` **có chạy** (khoảng 2,1–2,3 s mỗi cụm) nhưng SCIP không tìm được nghiệm rẻ hơn nghiệm khởi đầu trong phần thời gian của tầng. Mô hình có biến nhị phân cho từng cặp xe–cổng–slot (cụm 1: 59 xe, 61 cổng, cửa sổ trung vị 32 slot) và mỗi tầng presolve lại từ đầu. Với nghiệm khởi đầu LLF mới, SCIP thường hết giờ ngay trong presolve. Trên Windows, OR-Tools báo trường hợp này là `ABNORMAL` nên trước đây bị ghi `SOLVER_ERROR`; nay được phân loại đúng là hết ngân sách (`TIME_BUDGET_EXHAUSTED`) và trả nghiệm LLF.

Gộp thời gian theo MPC là tham số cấu hình: `MPC_BLOCK_MINUTES` (15 = không gộp, 30 hoặc 60) và `MPC_FINE_HOURS` (số giờ đầu giữ slot 15 phút, mặc định 2). Trong vùng gộp, mọi slot 15 phút của một khối dùng chung biến bật và công suất; lịch trả về vẫn theo slot 15 phút. Nếu lưới gộp không đạt được mức thiếu điện của nghiệm LLF, solver trả LLF với `SEED_NOT_IMPROVED`. Trên kịch bản 100 request, chỉ cấu hình 60 phút/2 giờ có lúc ra nghiệm MILP (cụm 1 thiếu điện 0,797 → 0 kWh), các cấu hình 15, 30 phút và 60 phút với 0/1/4 giờ đều có cụm hết giờ trong presolve. Kết quả chưa ổn định nên **mặc định vẫn là 15 phút (tắt gộp)**; sẽ đo lại sau khi tách bài toán ở EV-N05. `/health` trả hai tham số này.

### Gán cổng cố định và Master LP (EV-N05)

- **`LP_MPC`** (nghĩa mới):
  1. Gán cổng: mỗi xe giữ đúng cổng mà LLF chọn. Xe chưa có cổng nhận cổng ứng viên bận ít nhất trong cửa sổ của xe.
  2. Giải công suất với cổng đã cố định. Dùng GLOP khi không cần biến nhị phân; vẫn là MILP (SCIP) khi có cổng ON_OFF hoặc cần giữ khối sạc liền.

  Mô hình nhỏ hơn MILP đầy đủ khoảng số cổng ứng viên lần. Đây là đường mặc định của `/ai/optimize` cho cụm dưới ngưỡng.
- **`MASTER_LP`**:
  1. Gán cổng như trên.
  2. Master LP (GLOP) giải bài toán liên tục trên toàn cụm, bỏ khối liền và độc quyền cổng, để biết trạm nào cần thêm công suất ở slot nào.
  3. Ngân sách trạm = tải của trạm trong nghiệm LLF + phần trần cụm còn dư chia theo nhu cầu đó. Luôn có Σ ngân sách ≤ trần cụm và ngân sách ≤ trần trạm.
  4. Các trạm giải song song bằng `MASTER_LP_THREADS` luồng (mặc định tối đa 4; SCIP nhả GIL khi giải, đo 2 lời giải: tuần tự 4,80 s → 2 luồng 2,70 s). Trạm có tối đa `STATION_MILP_LIMIT=80` request giải bằng MILP cổng cố định, một tầng duy nhất M·thiếu điện có trọng số + chi phí (M = 1000 × giá cao nhất + 1), khởi đầu từ phần LLF của trạm. Trạm lớn hơn giữ LLF.
  5. Cân bằng lại theo giá nghẽn: phần trần cụm còn trống được cấp thêm cho các trạm còn thiếu điện theo tỷ lệ điện thiếu, rồi giải lại các trạm đó.
  6. Validator kiểm tra nghiệm ghép; nghiệm lỗi hoặc không tốt hơn LLF thì trả LLF với `SOLVER_ERROR` hoặc `SEED_NOT_IMPROVED`.

  `stage_ms` có `llf_seed`, `master_lp`, `stations`, `rebalance`, `total`.
- **Ổn định số học**: SCIP chấp nhận vi phạm ràng buộc cỡ 1e-6 tương đối, còn Validator chỉ cho 1e-6 tuyệt đối. Sau khi trích nghiệm, các vi phạm trần nhỏ hơn 1e-3 kW được sửa bằng cách **giảm** công suất (không bao giờ nới trần), và điện thiếu được tính lại từ chính các dòng công suất. MILP chừa 10% ngân sách vì SCIP trên Windows có thể dừng trễ vài trăm ms sau khi bị ngắt.

Số đo ngày 10/12/2026, cùng máy và dữ liệu với bảng EV-N04 (CSV `0a8d419`, TOU). **Dữ liệu này là catalog hiện tại: 97 cổng cho 15 trạm ACTIVE, giả định mở 24h. Cần đo lại sau khi có dữ liệu cổng mới**. "Thiếu" là kWh điện thiếu; thời gian là `solve_ms` toàn lượt, 1 lượt chạy.

| Kịch bản | LLF | MILP_MPC (đầy đủ) | LP_MPC | MASTER_LP |
|---|---|---|---|---|
| 100, cụm 1 (59 xe) | thiếu 0,797; 3.959.222 đ | hết giờ → LLF | **thiếu 0**; 3.960.857 đ; 4,4 s | **thiếu 0**; 3.960.857 đ; 0,33 s |
| 100, cụm 2 (41 xe) | thiếu 16,775; 2.413.418 đ | không cải thiện; 10,2 s | **thiếu 0**; 2.458.710 đ; 3,1 s | **thiếu 0**; 2.458.710 đ; 0,47 s |
| 500, cụm 1 (294 xe) | thiếu 1.066,565; 23.111.391 đ | → MASTER_LP | → MASTER_LP | **thiếu 998,148**; 23.233.033 đ; 7,5 s |
| 500, cụm 2 (206 xe) | thiếu 1.482,468; 15.260.439 đ | thiếu như LLF, 15.282.148 đ; 11,2 s | | không tốt hơn → LLF; 7,2 s |
| 1.000, hai cụm (ngân sách 2 s) | | | | không kịp cải thiện → LLF; 2,1–2,2 s |

Chi phí tăng nhẹ khi thiếu điện giảm vì giao thêm điện. Ở 100 request, MASTER_LP cho cùng kết quả với LP_MPC nhưng nhanh hơn khoảng 7–13 lần. Ở 500 cụm 2, một lần đo trước trong ngày cho thiếu điện 1.238,7 kWh, nên kết quả còn dao động theo thời gian giải và tải máy. Bảng chỉ là đo chẩn đoán; benchmark chính thức (EV-N07) chờ dữ liệu cổng mới.

Ngân sách mặc định là `DEFAULT_TIME_BUDGET_MS=10000` cho snapshot dưới 300 request. Từ 300 request, mặc định là `LARGE_SCENARIO_TIME_BUDGET_MS=2000`, đồng thời đây là giới hạn trên cho ngân sách người gọi gửi vào. Khi số request cần giải sau chuẩn hóa vượt `DECOMPOSE_THRESHOLD=250`, `MILP_MPC`, `LP_MPC` và đường mặc định của API chuyển sang `MASTER_LP` (tách theo trạm, xem bên dưới) thay vì đổ cả cụm về LLF như trước EV-N05. Giá trị `THRESHOLD_EXCEEDED` vẫn giữ trong enum để tương thích nhưng không còn được sinh ra.

Benchmark nhận một trong hai nguồn dữ liệu: snapshot inline hoặc scenario_id tương ứng với `ai_engine/data/scenarios/<id>.json`. Ví dụ demo đã có sẵn. Các lượt chạy tuần tự trên cùng snapshot và cùng seed. Bảng `summary` có KPI trung bình, số lần vượt trần lớn nhất, thời gian trung bình và độ lệch chuẩn tổng thể. `kpi.interruptions` đếm số lần bật lại sau khi ngừng sạc, bằng 0 ở lịch hợp lệ. Trường này có thể là `null` khi thiếu phép đo. `actual_algorithms` cho biết nếu MILP đã rơi về LLF. ASAP được phép vượt giới hạn trạm và cụm để đo tác dụng của điều phối. Danh mục `Algorithm` chỉ gồm thuật toán chạy được thật (`MILP_MPC`, `LP_MPC`, `MASTER_LP`, `LLF`, `FCFS`, `EDF`, `EQUAL_SHARE`, `ASAP`), khớp với `GET /health`; tên lạ bị từ chối bằng HTTP 422. NSGA-II và CP-SAT nằm ngoài phạm vi prototype.

### Cam kết kWh, kiểm tra khả thi, làm tròn theo giờ (EV-N06)

**Cam kết kWh.** Khi người dùng xác nhận lịch (CONFIRMED), Backend ghi `committed_kwh` = số kWh lịch đang cấp cho cả phiên và `commit_until` = giờ rời. Snapshot gửi hai trường này cho request CONFIRMED/CHARGING. Chỉ cam kết số kWh: solver vẫn được dời giờ và cổng. Cam kết hết hiệu lực khi tới giờ rời hoặc `commit_until`, khi NO_SHOW, hoặc khi người dùng sửa giờ/SOC (trigger DB xóa hai trường).

- `MILP_MPC`, `LP_MPC`, `MASTER_LP` (cả Master LP lẫn bài toán con trạm): ràng buộc cứng `cấp ≥ cam kết còn lại`. Validator chế độ strict loại nghiệm phá cam kết cứng.
- Cổng khóa hỏng, trạm có cổng cùng đầu nối đang MAINTENANCE/OFFLINE, hoặc xe không còn đủ slot về mặt vật lý: cam kết hạ thành phạt rất nặng (tầng tối ưu đầu tiên; ở bài toán con một tầng thì hệ số lớn hơn mọi priority).
- Không lịch nào giữ đủ mọi cam kết cứng: trả LLF với `fallback_reason = COMMITMENT_INFEASIBLE`.
- LLF không bảo đảm cứng được: xe còn thiếu so với cam kết đứng đầu thứ tự mỗi slot; lượt thường phá cam kết của xe nào thì chạy lại, giữ chỗ cổng cho đúng những xe đó.
- Mỗi `request_results[]` có `committed_kwh` và `commitment_met`; `kpi.commitment_breaches` đếm số xe không giữ được. Backend gửi thông báo khẩn `COMMITMENT_BROKEN` khi một cam kết vừa bị phá (lượt trước còn giữ đủ).

**Kiểm tra khả thi: `POST /ai/feasibility`.** Body `{snapshot, request_id, max_alternatives ≤ 3}`. LLF xếp các xe hiện có, rồi đặt xe mới vào phần trần trạm/cụm và cổng còn trống, nên xe mới không lấy điện của xe đã đặt. Trả `status` (FULL/PARTIAL/NONE), ước lượng cho đúng yêu cầu và tối đa 3 phương án nạp được nhiều hơn khi chưa đủ: dời giờ ±1–2 giờ, ở lại thêm 1–2 giờ, trạm khác cùng cụm và đầu nối. Backend gọi đồng bộ khi đặt lịch với timeout 3 s (`FEASIBILITY_TIME_BUDGET_MS=1500` cho LLF); AI lỗi thì `feasibility = null` và đơn vẫn được nhận.

**Làm tròn theo giờ** (`hourly_rounding`, mặc định tắt): khối bắt đầu lúc :00, số slot sạc L thỏa L = 4q − e với e ∈ {0, 1}, tức sạc xong xe giữ cổng tối đa 1 slot (15 phút) trong giới hạn 15–20 phút đã chốt. MILP ràng buộc cứng và chặn xe khác dùng cổng trong slot giữ đó. LLF chỉ bắt đầu lúc :00 rồi kéo dài khối ở công suất sàn khi còn chỗ; không được thì Validator ghi vào `rounding_misses` và lời giải thích nói rõ.

**Số đo chẩn đoán** (i5-13420H, Python 3.13, kịch bản tổng hợp seed 42: 6 trạm, trần trạm 30 kW, trần cụm 108 kW, giá TOU; khoảng 30% xe được xác nhận với cam kết = phần lịch đang cấp; **dữ liệu mô phỏng, không phải benchmark**):

| Đo | Kết quả |
|---|---|
| `/ai/feasibility`, 100 / 500 / 1.000 request (5 lượt) | trung vị 18 / 47 / 243 ms |
| Đường mặc định 100 request, không / có cam kết | thiếu 75,75 / 116,32 kWh; 0 phá cam kết; 0 vượt trần; 0 gián đoạn |
| Đường mặc định 300 request (MASTER_LP), không / có cam kết | thiếu 2.134,93 kWh ở cả hai; 0 phá cam kết |

Ở 100 request, cam kết lấy từ chính lịch không cam kết (thiếu 75,75 kWh), nên vẫn có lịch giữ đủ cam kết mà thiếu bằng mức đó. Solver chỉ đạt 116,32 kWh vì LLF khởi đầu phải giữ chỗ cổng (thiếu 127,93 kWh so với 85,52 kWh khi không giữ) và SCIP không hội tụ trong ngân sách 10 s. Cần warm-start từ lịch cũ (Backend gửi cả phần tương lai của lịch đang hiệu lực) để thu hẹp khoảng này.

### Số đo trên dữ liệu scenario đã commit

Các bảng dưới đây đo phiên bản trước EV-N04 (LLF chưa xét giá) và sẽ được đo lại ở EV-N07. Kết quả ngày 20/11/2026 lấy từ [benchmark_real.json](benchmark_real.json), đo với seed 42 trên CSV tại `14cec6f`. JSON lưu SHA-256 của từng CSV. Chạy lại từ thư mục gốc:

```sh
python -m ai_engine.scripts.benchmark_real --dataset-ref 14cec6f
```

Mỗi cụm dùng một lượt `POST /ai/benchmark` qua FastAPI TestClient cho mỗi biểu giá. Script cộng chi phí, điện thiếu, số lần vượt trần và `solve_ms` của hai cụm. Tỷ lệ đúng hạn được tính theo số request. Đỉnh lấy từ tổng tải hai cụm ở cùng slot. `solve_ms` phụ thuộc máy và tải khi chạy. JSON giữ cấu trúc `milestones → tariffs → algorithms`, ghi thuật toán thực tế, trạng thái và lý do fallback theo cụm khi có dữ liệu chi tiết.

Benchmark yêu cầu MILP ở mốc 100 và 500. Ở mốc 1.000 và 10.000, benchmark chỉ chạy LLF, EDF, FCFS, EQUAL_SHARE và ASAP để đo thông lượng. Bộ 10.000 mang nhãn `LLF_THROUGHPUT_ONLY` vì nhu cầu vượt khả năng cấp trong 24 giờ.

### MILP so với LLF trên cùng request

Ở mốc 100, cả hai cụm trả nghiệm MILP ở trạng thái `FEASIBLE`. Ở mốc 500, cụm 1 (294 request) dùng LLF với `FALLBACK / THRESHOLD_EXCEEDED`. Cụm 2 (206 request) trả nghiệm MILP `FEASIBLE / NONE`. Bảng chỉ tính các cụm có nghiệm MILP. Phần trăm giảm dùng LLF làm mẫu số. Chênh lệch đúng hạn tính bằng điểm phần trăm.

| Mốc và phạm vi | Giá (đ/kWh) | Giảm chi phí | Giảm đỉnh | Chênh đúng hạn |
|---|---|---:|---:|---:|
| 100, cả hai cụm | 2.000 | 0,0000% | 0,4411% | 0,0000 |
| 100, cả hai cụm | TOU | 0,0000% | 0,4411% | 0,0000 |
| 500, chỉ cụm 2 | 2.000 | -0,0075% | 0,0000% | -2,4272 |
| 500, chỉ cụm 2 | TOU | 0,3055% | 0,0000% | -2,4272 |

### KPI của hai cụm gộp lại

Giá cố định là 2.000 đ/kWh. TOU dùng ba mức 1.620/2.700/4.212 đ/kWh từ `data/tariff_window_cleaned.csv`. Dòng “LLF + MILP_MPC” ghi kết quả khi yêu cầu MILP ở mốc 500, theo thứ tự cụm 1 rồi cụm 2. Tất cả các dòng dưới đây có 0 lần vượt trần. Bảng làm tròn khi hiển thị.

| Request | Giá | Thực chạy | Đúng hạn | Thiếu (kWh) | Chi phí (đ) | Đỉnh (kW) | Gián đoạn | solve_ms |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| 100 | Cố định | MILP_MPC | 94% | 17,5719 | 4.909.489,60 | 681,0700 | 0 | 16.301,97 |
| 100 | Cố định | LLF | 94% | 17,5719 | 4.909.489,60 | 684,0876 | 0 | 12,57 |
| 100 | TOU EVN | MILP_MPC | 94% | 17,5719 | 8.276.432,26 | 681,0700 | 0 | 16.278,36 |
| 100 | TOU EVN | LLF | 94% | 17,5719 | 8.276.432,26 | 684,0876 | 0 | 37,07 |
| 500 | Cố định | LLF + MILP_MPC | 72% | 2.549,0329 | 27.541.933,80 | 850,0000 | 0 | 10.775,15 |
| 500 | Cố định | LLF | 73% | 2.549,4269 | 27.541.145,80 | 850,0000 | 0 | 83,11 |
| 500 | TOU EVN | LLF + MILP_MPC | 72% | 2.549,0329 | 42.256.368,57 | 850,0000 | 0 | 10.886,23 |
| 500 | TOU EVN | LLF | 73% | 2.549,4269 | 42.306.055,65 | 850,0000 | 0 | 88,40 |
| 1.000 | Cố định | LLF | 58,6% | 5.187,7256 | 22.264.547,40 | 850,0000 | 0 | 204,98 |
| 1.000 | TOU EVN | LLF | 58,6% | 5.187,7256 | 34.125.737,89 | 850,0000 | 0 | 161,47 |
| 10.000 | Cố định | LLF | 1,59% | 222.733,0836 | 45.260.954,60 | 850,0000 | 0 | 1.844,59 |
| 10.000 | TOU EVN | LLF | 1,59% | 222.733,0836 | 62.528.486,17 | 850,0000 | 0 | 1.867,07 |

Ở mốc 10.000, nhu cầu là 245.363,5609 kWh trên khả năng cấp 20.400 kWh trong 24 giờ. Tỷ lệ đúng hạn của LLF là 1,59%.

### So sánh trước và sau trên cùng dữ liệu

Đo lại cả hai phiên bản trên cùng máy Windows với seed 42. Cột chi phí là `(ASAP − phương án yêu cầu MILP_MPC) / ASAP`. Dấu âm cho biết chi phí tổng cao hơn ASAP. Hai cột dạng bộ ba theo thứ tự MILP_MPC được yêu cầu, LLF và ASAP. Mốc 500 của phương án yêu cầu MILP_MPC gồm LLF ở cụm 1.

| Request | Giá | Biên chi phí so với ASAP | MILP_MPC solve_ms | Vượt trần | Gián đoạn |
|---:|---|---:|---:|---:|---:|
| 100 | Cố định | 0,00% → 0,00% | 15.698,17 → 16.301,97 | 0/0/0 → 0/0/0 | 0/0/0 → 0/0/0 |
| 100 | TOU EVN | 0,00% → 0,00% | 15.762,57 → 16.278,36 | 0/0/0 → 0/0/0 | 0/0/0 → 0/0/0 |
| 500 | Cố định | -18,75% → -19,31% | 10.696,77 → 10.775,15 | 0/0/53 → 0/0/53 | 104/104/0 → 0/0/0 |
| 500 | TOU EVN | -15,73% → -16,29% | 10.981,67 → 10.886,23 | 0/0/53 → 0/0/53 | 104/104/0 → 0/0/0 |

Ở mốc 100, tất cả thuật toán được đo đều có 0 gián đoạn trước và sau. Ở mốc 500, cả hai biểu giá ghi `MILP_MPC`, `LP_MPC` và `LLF` 104 → 0, `EDF` 37 → 0, `FCFS` 10 → 0, `EQUAL_SHARE` và `ASAP` 0 → 0. Số gián đoạn của bản trước được tính lại từ từng lịch cấp điện.

## Huấn luyện dự báo

```sh
python -m ai_engine.scripts.make_fake_history --months 4 --seed 42 --output history.csv
```

```python
import pandas as pd
from ai_engine.forecast import train, predict

history = pd.read_csv("history.csv")
for name in ("HOURLY_MEAN", "RANDOM_FOREST", "XGBOOST"):
    result = train(history, name, cluster_id="demo", holidays=["2025-01-01"])
    print(name, result["metrics"], result["artifact"])
points = predict("demo", history, horizon_hours=24, model="BEST")
```

Dùng lịch sử của từng cụm để huấn luyện và lưu artifact trước khi chọn mô hình đã huấn luyện.

Có thể truyền lịch sử dưới dạng list hoặc DataFrame. Nếu có cột cluster_id, huấn luyện/lấy dự báo theo đúng cụm. Tính feature theo giờ Việt Nam: giờ trong ngày, thứ, cuối tuần, lễ, số lượt đúng 24/168 giờ trước và trung bình 24 giờ trước. Lag thiếu dùng -1, giờ thiếu trong lịch sử không được coi là 0 lượt. Danh sách ngày lễ cấu hình qua tham số holidays hoặc biến môi trường EV_VN_HOLIDAYS (YYYY-MM-DD phân cách bằng dấu phẩy). Mặc định danh sách rỗng. Cần truyền ngày nghỉ thực tế cho từng năm.

Giữ 20% quan sát cuối làm tập đánh giá. Mỗi khối tối đa 24 quan sát dùng dự báo trước đó trong cùng khối để tính lag. Sau đánh giá, fit lại trên toàn bộ lịch sử và lưu artifact tại `ai_engine/models/<mã băm cụm>/<MODEL>.joblib`. BEST so MAE trên cùng dữ liệu đánh giá. API trả model thực tế, metrics gồm MAE/RMSE theo đơn vị lượt/giờ, warnings và predictions. Khi có dưới 336 giờ quan sát hoặc thiếu artifact phù hợp, API tính Hourly Mean từ lịch sử gửi lên, đồng thời vẫn đo MAE/RMSE holdout của Hourly Mean khi có từ 24 giờ lịch sử; dưới 24 giờ thì metrics là null.

`POST /ai/forecast/train` nhận `cluster_id`, `history` (đã điền 0 cho giờ trống) và `models` (mặc định RANDOM_FOREST, XGBOOST), luôn huấn luyện kèm Hourly Mean làm mốc, lưu artifact và trả MAE/RMSE từng model cùng `best_model`.

Phía Backend, `backend/forecast_pipeline.py` dựng lịch sử theo **lượt check-in thực tế**: mỗi request có phiên sạc đếm một lần theo giờ bắt đầu phiên đầu tiên, giờ không có lượt điền 0, mặc định bỏ phiên mô phỏng. `POST /api/v1/admin/forecast` và `POST /api/v1/admin/forecast/train` gọi AI rồi lưu vào `forecast_model`/`demand_forecast`, với `metrics_json` có `data_label` REAL/SIMULATED. `GET /api/v1/admin/forecast` trả bản mới nhất cho mỗi giờ. Chạy định kỳ bằng cron: `python -m backend.forecast_pipeline --all --train` mỗi ngày và `python -m backend.forecast_pipeline --all` mỗi giờ. Forecast chỉ trả số lượt đến, độc lập với ngân sách công suất và lịch sạc.

## Kiểm thử

```sh
# TestClient của FastAPI cần httpx trong môi trường kiểm thử.
python -m pip install httpx
python -m pytest ai_engine/tests -q
python -m ai_engine.schemas
```

## Các file

| File hoặc thư mục | Chức năng |
|---|---|
| schemas.py | Hợp đồng Pydantic, enum, JSON Schema cho Backend |
| normalizer.py | Chuyển timestamp, giá và cửa sổ sạc thành dữ liệu theo slot |
| baselines.py | Năm thuật toán đối chứng (LLF có bước dời khối theo giá) và tính KPI |
| optimizer_milp.py | Bộ giải SCIP/GLOP, warm start LLF, mục tiêu nhiều lượt, gán cổng cố định và Master LP |
| validator.py | Kiểm tra độc lập ràng buộc và điều hành fallback |
| explainer.py | Tính kết quả từng xe, diễn giải theo slot thực tế |
| forecast.py | Huấn luyện, chọn model, lưu artifact và dự báo theo giờ |
| service.py | Chạy pipeline optimize trong worker và chuyển kết quả sang JSON |
| main.py | FastAPI, timeout tiến trình, benchmark, forecast và health |
| scripts/make_fake_history.py | Sinh 3–6 tháng dữ liệu giả có chu kỳ và nhiễu |
| scripts/benchmark_real.py | Gọi `/ai/benchmark` trên CSV theo Git ref và xuất kết quả đo |
| data/scenarios/demo.json | Snapshot ví dụ cho benchmark theo ID |
| benchmark_real.json | KPI đo được trên các scenario CSV 100, 500, 1.000 và 10.000 request |
| samples/ | Snapshot, lịch và bộ JSON Schema mẫu |
| tests/ | Test solver, dữ liệu, forecast và HTTP |
| requirements.txt | Các phụ thuộc chạy service |

## Xuất mẫu cho FE/BE

Chạy từ thư mục cha của `ai_engine/`, trong cùng môi trường đã cài requirements và httpx:

```sh
python -m ai_engine.scripts.export_samples
python -m uvicorn ai_engine.main:app --port 8001
```

Lệnh đầu dùng FastAPI TestClient, không cần bật server. Script ghi nguyên body request và response vào `ai_engine/handover/` sau khi kiểm tra bốn ca và xuất OpenAPI. Mẫu shortfall có cả request để Khoa tái hiện. Đối chiếu các cột DB và ý nghĩa expected_soc trong `handover/FIELD_MAPPING.md`. Lệnh thứ hai mở server thật; gọi `GET http://127.0.0.1:8001/health` để kiểm tra.

## Chạy bằng Docker

Từ thư mục cha của `ai_engine`, chạy:

```sh
cd ai_engine
docker compose -f docker-compose.ai.yml up -d --build
curl -fsS http://localhost:8001/health
curl -fsS -H "Content-Type: application/json" --data-binary @samples/page20_input.json http://localhost:8001/ai/optimize
docker compose -f docker-compose.ai.yml down
```

Compose gắn thư mục `./models` vào container. Trên Linux, cấp quyền ghi thư mục này cho UID 10001 để lưu mô hình. Có thể đặt `WORKERS` (1), `LOG_LEVEL` (info), `DEFAULT_TIME_BUDGET_MS` (10000), `LARGE_SCENARIO_TIME_BUDGET_MS` (2000), `DECOMPOSE_THRESHOLD` (250), `MPC_BLOCK_MINUTES` (15), `MPC_FINE_HOURS` (2), `MASTER_LP_THREADS` (tối đa 4) và `STATION_MILP_LIMIT` (80) trước khi khởi động. `/health` trả các giá trị này cùng ngưỡng request nhỏ 300. Để kiểm thử ngoài Docker, cài `python -m pip install -r ai_engine/requirements-dev.txt` từ thư mục cha.

## Chạy trên Windows

Các script và pytest tự cấu hình đầu ra UTF-8. Có thể chạy từ thư mục gốc bằng `python -m ai_engine.scripts.acceptance_check`. Trong PowerShell, khuyến nghị đặt `$env:PYTHONUTF8 = "1"` để các công cụ Python khác cũng dùng UTF-8. Biến này là tùy chọn.
