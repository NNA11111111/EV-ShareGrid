# Tiến độ Giai đoạn 8 – Bảo mật và vận hành

Căn cứ: `docs/Ke_hoach_sua_loi_2026-12-13.md` mục 11, Q9 = A, Q10 = A. Cập nhật 14/12/2026.

## Trạng thái từng mã

| Mã | Trạng thái | Việc đã làm | PR |
|---|---|---|---|
| V2-08, V2-44 | Xong | Service `web` (nginx) có IP cố định `10.231.0.10` trên mạng riêng `edge` (`10.231.0.0/28`, đổi qua `EDGE_SUBNET`/`WEB_PROXY_IP`); `web` chỉ nằm trên `edge` nên mọi kết nối tới backend đều đi từ IP đó. Backend chỉ tin `X-Forwarded-For` từ `WEB_PROXY_IP`. Giới hạn đăng nhập theo IP 1.000/phút, đăng ký 200/phút; theo (email, IP) giữ 20/phút. Bộ đếm tính theo từng tiến trình backend. | monster9k #90, NNA #25 |
| V2-38 | Xong | Migration `370_app_user_password_changed_at.sql`. Token có `iat` trước `password_changed_at` bị từ chối (401 `AUTH_INVALID`). Đổi mật khẩu trả token mới, app lưu token đó. | monster9k #90, NNA #25 |
| V2-06 | Xong | Đăng ký và đổi mật khẩu dùng chung 8–128 ký tự (backend + form đổi mật khẩu trong app). | monster9k #90, NNA #25 |
| V2-11 | Xong | `ENV=production` (mặc định) tắt `/docs`, `/redoc`, `/openapi.json`. | monster9k #90, NNA #25 |
| V2-29 | Xong | nginx: `server_tokens off`, CSP, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, `Permissions-Policy`. | monster9k #93 |
| V2-41 | Xong | `backend/Dockerfile` chạy uid 10001; chỉ `/app/data` ghi được (catalog-seed xuất CSV). | monster9k #93 |
| V2-30 | Xong | 14 TTF Bricolage Grotesque + Plus Jakarta Sans (200–800, kèm OFL) trong `assets/fonts/`, tắt tải font qua mạng, bỏ cờ `DEMO_OFFLINE`. | monster9k #93 |
| V2-16 | Xong | Migration `371_power_slot_checks.sql`: `station_power_kw >= 0`, `grid_limit_kw > 0`, `slot_start` chia hết 900 giây. Seed hiện có (111 trạm, 4 cụm) không vi phạm. Volume cũ có dòng vi phạm: thêm `NOT VALID`, chỉ `VALIDATE` khi sạch. | PR phần 3 |
| V2-10 | Xong phần của GĐ8 | Bỏ import thừa ở `routes/auth.py`, `notification_stream.py`, `routes/request_actions.py`. `jobs.py`, `routes/admin_benchmark.py` đã sạch trên develop. | #90, PR phần 3 |
| V2-12 | Không làm | README – để bước cuối (Giai đoạn 10). | – |

## Kiểm thử

- Phần 1: `scripts/test.sh all` backend 413 + AI 281 passed; `flutter test` 263 passed; CI xanh cả 2 repo.
- Phần 2: backend 407 passed; `flutter test` 263 passed. Kiểm thật bản `flutter build web` qua nginx với cấu hình mới: không có vi phạm CSP, font nạp từ `assets/`, CanvasKit từ gstatic, ô bản đồ OSM tải được, tên miền lạ bị chặn. Image backend chạy `uid=10001(app)`.
- Phần 3: backend 417 + AI 281 passed.
- Kiểm thật proxy tin cậy bằng container: qua nginx, `X-Forwarded-For` client tự đặt bị ghi đè; gọi thẳng backend từ container khác kèm header giả thì backend bỏ qua.

## Việc còn lại / ghi chú

- `ai_engine/baselines.py:472` (biến `dt` không dùng) thuộc phiên thuật toán (GĐ3+4), chưa sửa ở đây.
- Token phát trong cùng giây với lúc đổi mật khẩu vẫn còn hiệu lực (so theo giây của `iat`).
- Giới hạn đăng nhập vẫn tính riêng từng tiến trình; kho đếm dùng chung (Q10 phương án B) để Giai đoạn 7 nếu chạy nhiều bản sao backend.
- Nếu `API_BASE_URL` khác origin của web, thêm origin đó vào `connect-src` trong `nginx/default.conf`.
- Lần `docker compose up` tới sẽ tạo mạng `edge` và tạo lại container `web`, `backend`; nếu `10.231.0.0/28` trùng mạng LAN thì đặt `EDGE_SUBNET` và `WEB_PROXY_IP` trong `.env`.
- Q9 có ý "rút thời hạn token": giữ `JWT_TTL_MINUTES=60` mặc định, chưa đổi.
