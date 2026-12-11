/// Kiểu dữ liệu hiển thị cho biểu đồ lịch theo slot 15 phút.
library;

enum TariffBand { offPeak, normal, peak }

class TariffWindow {
  const TariffWindow(this.start, this.end, this.band, this.price);

  /// Giờ trong ngày dạng số thập phân, ví dụ 9.5 là chín giờ rưỡi.
  final double start;
  final double end;
  final TariffBand band;
  final int price;
}

class ScheduleSlot {
  const ScheduleSlot(this.start, this.kw);

  /// Giờ bắt đầu slot 15 phút, ví dụ 8.25 = 08:15.
  final double start;
  final double kw;
}
