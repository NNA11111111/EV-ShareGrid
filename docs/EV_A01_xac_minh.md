# EV-A01 – Xác minh 4 điểm văn bản cho định vị "Hướng B"

> Ngày tra: **11/12/2026**. Hướng B = điều phối bãi sạc dùng chung có trần công suất (campus, chung cư, cơ quan, bãi xe máy), mục 13.1 và 13.5 trong `docs/Danh_gia_du_an_EV_ShareGrid.pdf`.
> Quy tắc: chỉ ghi số điều/khoản và tóm tắt ngắn, không chép đoạn dài. Không lấy được bản gốc thì ghi rõ. Không có trích dẫn nào ở đây được suy đoán.

## Thang mức xác minh

| Mức | Nghĩa |
|---|---|
| `CHUA_XAC_MINH_THUC_DIA` | Cần hỏi/đến tận nơi, chưa làm |
| `DA_XAC_DINH_VAN_BAN` | Đã biết số hiệu văn bản và nội dung qua nguồn thứ cấp (báo, trang tổng hợp), các nguồn khớp nhau |
| `DA_DOI_CHIEU_VAN_BAN_GOC` | Đã đọc bản gốc (PDF có chữ ký/đóng dấu) hoặc toàn văn trên trang văn bản pháp luật |
| `NGUOI_DUNG_CUNG_CAP` | Người dùng/thành viên nhóm cho biết thông tin về một điểm sạc thật, chưa kèm bằng chứng (ảnh hóa đơn, công tơ) |
| `DA_XAC_MINH_THUC_DIA` | Có bằng chứng tại chỗ (ảnh công tơ, hóa đơn, trả lời của ban quản lý) |

## Bảng tổng hợp

| Mục | Đầu việc | Kết quả xác minh (11/12/2026) | Nguồn đối chiếu | Mức xác minh | Cần làm thêm | Kết luận cho Hướng B |
|---|---|---|---|---|---|---|
| **A01-1/4** | Công tơ và hợp đồng giá điện ở bãi sạc campus/chung cư | **Thông tin người dùng cung cấp ngày 11/12/2026:** bãi sạc cụ thể mà người dùng nắm được tính tiền điện **đúng theo biểu giá sạc xe điện theo khung giờ (TOU) của EVN**, tức giá trong `data/tariff_window_cleaned.csv` (khung giờ QĐ 963, đơn giá sạc xe điện hạ áp đến 1 kV theo QĐ 2892: bình thường 2.700, thấp điểm 1.620, cao điểm 4.212 đ/kWh), **không phải giá 1 giá**. **Chưa kèm** ảnh hóa đơn hay ảnh mặt công tơ; tài liệu này chưa ghi tên bãi, cấp điện áp đấu nối, công tơ riêng hay chung. Gián tiếp: QĐ 963 nêu căn cứ TT 60/2025/TT-BCT về đối tượng **bắt buộc** mua điện theo giá thời gian (sản xuất, kinh doanh qua máy biến áp ≥ 25 kVA hoặc ≥ 2.000 kWh/tháng), theo tóm tắt của EVN; chưa đọc bản gốc TT 60 | Người dùng cung cấp (11/12/2026, chưa có bằng chứng); bài EVN về QĐ 963 (23/04/2026) | `NGUOI_DUNG_CUNG_CAP` (chưa đạt `DA_XAC_MINH_THUC_DIA`) | Xin ảnh hóa đơn tiền điện hoặc mặt công tơ 3 giá của bãi (che mã khách hàng), ghi tên bãi và cấp điện áp; có bằng chứng thì nâng lên `DA_XAC_MINH_THUC_DIA` | **TOU là kịch bản chính** cho bãi Hướng B (benchmark N07, báo cáo, demo chi phí). Biến thể **FLAT 2.700 đ/kWh chỉ để so độ nhạy**: tách phần lợi ích do dời giờ theo TOU với phần do chia trần công suất. Khi nói "dời giờ sang thấp điểm giảm chi phí điện của bãi" phải ghi nguồn là thông tin người dùng cung cấp, chưa có hóa đơn. Nếu bãi đấu nối trung áp thì đơn giá đổi (xem A01-2/4) |
| **A01-2/4** | Biểu giá sạc xe điện (QĐ 2892/QĐ-BCT) và khung giờ (QĐ 963/QĐ-BCT) | **Khung giờ – đã đọc bản gốc QĐ 963** (ký 22/4/2026, KT. Bộ trưởng, Thứ trưởng Nguyễn Hoàng Long): Điều 1 khoản 1 cao điểm T2–T7 17h30–22h30, CN không có; khoản 2 bình thường T2–T7 06h00–17h30 và 22h30–24h00, CN 06h00–24h00; khoản 3 thấp điểm 00h00–06h00 mọi ngày; Điều 3 khoản 1 hiệu lực từ 22/4/2026. Bản gốc QĐ 963 **không** có điều khoản về cài lại công tơ. **Biểu giá – chưa đọc được bản gốc QĐ 2892** (trang văn bản bị chặn bot, EVN không đăng PDF). Theo hai bài báo độc lập: ban hành 31/10/2026, áp dụng 01/11/2026 (Điều 3), giá chưa VAT (Điều 1), sạc xe điện ở mục 3.2 phụ lục: 3.2.1 trung áp trên 1 kV 2.549 / 1.534 / 3.758; 3.2.2 hạ áp đến 1 kV 2.700 / 1.620 / 4.212 đ/kWh (bình thường / thấp điểm / cao điểm) | QĐ 963 bản gốc: [PDF trên evn.com.vn](https://www.evn.com.vn/userfile/User/minhhanh/files/2026/4/1_QD-BCT_2026_963_30f7a-20260423202657276.pdf), lưu tại `docs/source/QD_963_QD-BCT_2026-04-22_khung_gio.pdf` (SHA-256 `b88d4873…450e14`). QĐ 2892: [LuatVietnam](https://luatvietnam.vn/tin-van-ban-moi/dien-sac-xe-dien-co-bieu-gia-rieng-cao-nhat-4212-dong-kwh-tu-ngay-01-11-2026-186-115348-article.html), [SGGP 05/11/2026](https://www.sggp.org.vn/chi-tiet-gia-ban-le-dien-ap-dung-tu-ngay-1-11-2026-post880092.html) | Khung giờ: `DA_DOI_CHIEU_VAN_BAN_GOC`. Đơn giá: `DA_XAC_DINH_VAN_BAN` | Tải PDF QĐ 2892 từ Cổng văn bản Bộ Công Thương hoặc Công báo (cần trình duyệt có người thao tác) để đối chiếu bảng 3.2.2 và trang phụ lục | `data/tariff_window_cleaned.csv` khớp cả khung giờ và đơn giá hạ áp. Khung giờ đủ điều kiện gắn nguồn gốc (QĐ 963 Điều 1). Đơn giá **chưa** gắn nhãn REAL: `source_ref` ghi rõ "theo báo chí, chưa đối chiếu phụ lục". Trung áp (1.534/2.549/3.758) chỉ ghi chú, không đưa vào seed vì chưa biết bãi đấu nối cấp nào (nối với A01-1/4). Giá là giá điện đầu vào bên vận hành trạm trả, chưa VAT |
| **A01-3/4** | TT 31/2026/TT-BXD (Sửa đổi 01:2026 QCVN 04:2021/BXD nhà chung cư) và QCVN 32:2026/BCT (TT 61/2026/TT-BCT) | **TT 31** (đọc toàn văn phần sửa đổi trên LuatVietnam): ký 15/6/2026, hiệu lực **15/12/2026** (Điều 2 khoản 1). Mục 2.10.2.1 b): mỗi phân vùng sạc ở tầng hầm/bán hầm ≤ 25 chỗ ô tô điện **hoặc** ≤ 50 chỗ mô tô/xe gắn máy/xe đạp điện (trên mặt đất 30 ô tô hoặc 80 xe máy; không áp dụng ngoài trời); cách nhau ≥ 2 m hoặc vách đặc không cháy cao ≥ 2 m. Mục 2.10.2.1 k): trụ sạc trong tầng hầm ≤ **22 kW** danh định; lớn hơn thì phải bảo đảm không sinh nhiệt và tiếng ồn quá giới hạn. Mục 2.11.4 b): 18 kWh là giới hạn dung lượng lưu trữ của **tủ đổi pin** mỗi phân vùng ở bán hầm/hầm 1, không phải giới hạn khu sạc. Điều 2 khoản 2: chung cư hiện hữu rà soát trong 6 tháng. Phạm vi mục 1.1.3: **chỉ nhà chung cư**. **QCVN 32** (đọc nguyên văn đến mục 3.6.2 trên LawPlayer, phần sau chỉ có tóm tắt): ký 29/9/2026, hiệu lực **01/7/2027** (Điều 2 khoản 1). Mục 1.1.5.1: **không** áp dụng cho trạm sạc trong công trình (tầng hầm, nhà để xe trong nhà); mục 1.1.5.4: không áp dụng cho trạm chỉ phục vụ nội bộ, không thương mại. Mục 3.3.8: công khai công suất, loại đầu nối, chế độ sạc… trước khi sạc; mục 3.5.4: dịch vụ thu tiền phải cho biết điện năng, thời gian, giá/cách tính và tổng tiền trước và trong giao dịch; mục 3.5.5: khi phối hợp công suất giữa các trụ phải có quản lý phụ tải tự động, giám sát giới hạn, về trạng thái an toàn khi lỗi điều khiển, và mô tả thuật toán trong hồ sơ kỹ thuật. Điều 2 khoản 2–3: trụ đã lắp hợp pháp được dùng tiếp; trạm đang hoạt động rà soát trong 6 tháng, khắc phục trong 24 tháng | TT 31: [LuatVietnam](https://luatvietnam.vn/dat-dai/thong-tu-31-2026-tt-bxd-sua-doi-quy-chuan-ky-thuat-quoc-gia-ve-nha-chung-cu-437972-d1.html). TT 61/QCVN 32: [LawPlayer (Công báo)](https://lawplayer.com/vn/act/vn-congbao-470621) | TT 31: `DA_DOI_CHIEU_VAN_BAN_GOC` (toàn văn phần sửa đổi, chưa xem PDF có dấu). QCVN 32: `DA_DOI_CHIEU_VAN_BAN_GOC` đến mục 3.6.2; mục 3.6.3 trở đi `DA_XAC_DINH_VAN_BAN` | Đọc nguyên văn QCVN 32 mục 3.6.3–4.7 (hiển thị trạng thái, lệnh điều khiển từ xa) trên Công báo khi có trình duyệt | Đây là ràng buộc **lắp đặt phần cứng và PCCC**, không phải chứng nhận cho thuật toán. Bãi mẫu Hướng B trong `DEMO_SEED` tôn trọng: cổng AC ≤ 22 kW, ô tô và xe máy là hai phân vùng riêng, ≤ 25 ô tô và ≤ 50 xe máy. Không tự áp giới hạn chung cư cho mọi bãi campus. Màn kết quả đã hiện kWh, chi phí, giờ, giải thích, phù hợp tinh thần mục 3.5.4. Mục 3.5.5 cho thấy "quản lý phụ tải tự động với giới hạn" là chức năng được quy chuẩn nhắc tới, nhưng phát lệnh trụ thật vẫn cần adapter và kiểm thử (ngoài phạm vi). Bãi trong tầng hầm nằm ngoài QCVN 32 (mục 1.1.5.1) |
| **A01-4/4** | Chính sách sạc miễn phí VinFast/V-GREEN | Ô tô (theo VnExpress 09/02/2026): khách **cá nhân** mua xe từ 10/02/2026 được miễn phí sạc **đến hết 10/02/2029**, tối đa **10 lần/tháng**; mua trước 10/02/2026: 3 năm từ ngày nhận xe, tối đa 10 lần/tháng; xe vận doanh độc quyền Xanh SM không giới hạn (VinFast 10 lần đầu, GSM phần còn lại). Bài báo không nói rõ ai trả tiền điện và mâu thuẫn "tại trạm V-GREEN" với "toàn quốc". Xe máy điện đổi pin (trang V-GREEN chính thức): 20 lượt đổi pin/tháng/xe đến 30/06/2028, chu kỳ 26 tháng trước–25 tháng này, hết lượt 9.000 đ/lượt; giá sạc ô tô niêm yết 3.858 đ/kWh (từ 19/03/2024) | [VnExpress](https://vnexpress.net/xe-dien-vinfast-sac-pin-mien-phi-den-nam-2029-5016208.html), [vgreen.net](https://vgreen.net/vi/san-pham-dich-vu?tab=oto). Trang vinfastauto.com chặn truy cập tự động | Ô tô: `DA_XAC_DINH_VAN_BAN`. Đổi pin xe máy: `DA_DOI_CHIEU_VAN_BAN_GOC` (trang V-GREEN) | Mở trang chính sách trên vinfastauto.com bằng trình duyệt có người thao tác, hoặc hỏi hotline V-GREEN 1900 23 23 89 | Người lái VinFast có thể trả 0 đ tại V-GREEN, nên **KPI chi phí là chi phí điện của bên vận hành bãi** (ban quản lý, đội xe, mạng không phải V-GREEN), không phải hóa đơn của người lái được miễn phí. Không hứa "giảm hóa đơn" cho người lái đang được miễn phí |

**Tình trạng chung (11/12/2026):** 3/4 điểm có văn bản; trong đó khung giờ QĐ 963, TT 31 và QCVN 32 (đến mục 3.6.2) đã đối chiếu văn bản gốc/toàn văn; đơn giá QĐ 2892 và chính sách VinFast ô tô mới có nguồn thứ cấp khớp nhau. Điểm 1 có **thông tin người dùng cung cấp**: bãi sạc cụ thể trả tiền điện theo biểu giá sạc xe điện TOU của EVN (giá trong `tariff_window_cleaned.csv`), chưa kèm ảnh hóa đơn/công tơ. Kết luận: **TOU là kịch bản chính, FLAT chỉ để so độ nhạy**. **Chưa tick Hoàn tất**: còn thiếu bằng chứng (ảnh hóa đơn hoặc công tơ) của điểm sạc thật đó.

## 1. Câu hỏi mẫu cho A01-1/4 (người dùng đi hỏi)

Gửi phòng quản trị cơ sở vật chất (bãi xe trường) hoặc ban quản lý chung cư có khu sạc tầng hầm:

1. Khu sạc xe điện có **công tơ riêng** không, hay dùng chung công tơ tòa nhà/bãi xe?
2. Hợp đồng mua điện với Điện lực theo nhóm giá nào: **kinh doanh**, **hành chính sự nghiệp**, **sinh hoạt**, hay **giá trạm sạc xe điện** (mục mới từ 01/11/2026)?
3. Công tơ là loại **1 giá** hay **3 giá** (có tách giờ cao điểm/thấp điểm)?
4. Điểm đấu nối ở **hạ áp (dưới 1 kV)** hay **trung áp**? Máy biến áp bao nhiêu kVA?
5. Thu tiền người sạc thế nào: theo kWh (bao nhiêu đ/kWh), theo lượt, gộp phí gửi xe, hay miễn phí?
6. Tổng công suất được phép cho khu sạc (aptomat tổng/máy biến áp) là bao nhiêu kW, có giới hạn số xe sạc cùng lúc không?

Bằng chứng nên xin: ảnh hóa đơn tiền điện (che mã khách hàng, số tài khoản), ảnh mặt công tơ, ảnh bảng giá thu tại bãi. Ghi vào bảng trên với mức `DA_XAC_MINH_THUC_DIA` và ngày hỏi.

**Hệ quả theo câu trả lời**

Ngày 11/12/2026 người dùng cho biết bãi sạc cụ thể trả theo TOU (dòng thứ hai bên dưới); dòng giá phẳng giữ để so độ nhạy.

| Nếu bãi trả | Hệ quả cho bài thi |
|---|---|
| Giá phẳng (1 giá) | Lợi ích dời giờ theo TOU của bãi bằng 0. Giá trị còn lại: chia trần công suất (không vượt aptomat/máy biến áp), công bằng, giảm thiếu điện, giảm đỉnh. Benchmark dùng biến thể FLAT |
| TOU (3 giá) – **áp dụng** theo thông tin người dùng 11/12/2026 | Có thêm lợi ích chi phí. Benchmark dùng biến thể TOU làm kịch bản chính, báo cáo tách phần do TOU và phần do chia trần |

## 2. Ghi chú hiển thị VAT và cấp điện áp

- Mọi đơn giá trong `tariff_window` là **chưa VAT** (QĐ 2892 Điều 1 theo LuatVietnam). Hóa đơn demo hiện tính theo giá chưa VAT; nếu hiển thị có VAT cần ghi rõ trên màn kết quả. A01 không sửa code.
- Seed chỉ dùng cấp **hạ áp đến 1 kV**. Biểu giá trung áp (2.549 / 1.534 / 3.758 đ/kWh) chỉ dùng khi biết bãi đấu nối trung áp.

## 3. Nguồn đã thử nhưng không đọc được

- `thuvienphapluat.vn` (QĐ 2892, QĐ 963, TT 61): trang bắt xác minh chống bot (HTTP 403). Không vượt qua.
- `vinfastauto.com`: HTTP 403 với truy cập tự động.
- `pbgdpl.cantho.gov.vn/quy-dinh-ve-gia-ban-dien`: HTTP 404.
- `evn.com.vn`: không có tin/PDF về QĐ 2892 tại thời điểm tra.
