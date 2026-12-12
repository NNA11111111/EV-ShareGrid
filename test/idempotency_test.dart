import 'dart:math';

import 'package:ev_sharegrid/data/idempotency.dart';
import 'package:flutter_test/flutter_test.dart';

/// Ghi lại đối số `max` của mọi lần gọi [nextInt].
class _RecordingRandom implements Random {
  _RecordingRandom(this._inner);

  final Random _inner;
  final maxes = <int>[];

  @override
  int nextInt(int max) {
    maxes.add(max);
    return _inner.nextInt(max);
  }

  @override
  double nextDouble() => _inner.nextDouble();

  @override
  bool nextBool() => _inner.nextBool();
}

/// V2-25: khóa idempotency trước đây sinh bằng `nextInt(1 << 32)`; trên web
/// `1 << 32 == 0` nên `nextInt(0)` ném RangeError và request không được gửi.
/// Chạy cả `flutter test --platform chrome test/idempotency_test.dart` để
/// kiểm trên trình duyệt.
void main() {
  test('khóa có dạng <prefix>-<32 ký tự hex>', () {
    expect(newIdempotencyKey('booking'), matches(r'^booking-[0-9a-f]{32}$'));
    expect(newIdempotencyKey('walkin'), matches(r'^walkin-[0-9a-f]{32}$'));
  });

  test('sinh được khóa bằng Random.secure() trên nền tảng đang chạy', () {
    final keys = {for (var i = 0; i < 500; i++) newIdempotencyKey('booking')};
    expect(keys, hasLength(500));
  });

  test('chỉ lấy từng byte bằng nextInt(256)', () {
    final random = _RecordingRandom(Random(42));
    final key = newIdempotencyKey('booking', random: random);

    expect(random.maxes, List.filled(16, 256));
    expect(key, matches(r'^booking-[0-9a-f]{32}$'));
  });

  test('byte 0 và 255 vẫn đủ 2 chữ số hex', () {
    expect(
      newIdempotencyKey('k', random: _FixedRandom([0, 255, 16, 1])),
      'k-${'00ff1001' * 4}',
    );
  });
}

class _FixedRandom implements Random {
  _FixedRandom(this._values);

  final List<int> _values;
  var _index = 0;

  @override
  int nextInt(int max) => _values[_index++ % _values.length];

  @override
  double nextDouble() => throw UnimplementedError();

  @override
  bool nextBool() => throw UnimplementedError();
}
