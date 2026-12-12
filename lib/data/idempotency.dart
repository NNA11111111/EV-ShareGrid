import 'dart:math';

/// Sinh khóa idempotency `<prefix>-<32 ký tự hex>` (16 byte ngẫu nhiên).
///
/// Mỗi lần chỉ lấy một byte bằng `nextInt(256)` để chạy đúng trên mọi nền
/// tảng: trên web (dart2js/DDC) phép dịch bit chỉ có 32 bit nên `1 << 32 == 0`
/// và `nextInt(0)` ném RangeError trước khi request được gửi (V2-25).
String newIdempotencyKey(String prefix, {Random? random}) {
  final source = random ?? Random.secure();
  final hex = StringBuffer();
  for (var i = 0; i < 16; i++) {
    hex.write(source.nextInt(256).toRadixString(16).padLeft(2, '0'));
  }
  return '$prefix-$hex';
}
