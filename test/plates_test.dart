import 'package:ev_sharegrid/data/plates.dart';
import 'package:flutter_test/flutter_test.dart';

/// Cùng bảng ví dụ với `backend/tests/test_plates.py` (ticket 14).
void main() {
  group('normalizePlate hợp lệ → dạng chuẩn backend lưu', () {
    for (final (raw, type, expected) in [
      ('43A-123.45', 'CAR', '43A-123.45'),
      ('43a-123.45', 'CAR', '43A-123.45'),
      ('43A12345', 'CAR', '43A-123.45'),
      ('  43A - 123 . 45 ', 'CAR', '43A-123.45'),
      ('43A–123.45', 'CAR', '43A-123.45'),
      ('43A-1234', 'CAR', '43A-1234'),
      ('51A-10001', 'CAR', '51A-100.01'),
      ('51LD-123.45', 'CAR', '51LD-123.45'),
      ('43-B1 123.45', 'MOTORBIKE', '43-B1 123.45'),
      ('43B1-12345', 'MOTORBIKE', '43-B1 123.45'),
      ('43b112345', 'MOTORBIKE', '43-B1 123.45'),
      ('43 - B1   123.45', 'MOTORBIKE', '43-B1 123.45'),
      ('29-AA 123.45', 'MOTORBIKE', '29-AA 123.45'),
      ('43-K1 1234', 'MOTORBIKE', '43-K1 1234'),
      ('43A12345', 'MOTORBIKE', '43-A1 2345'),
      ('43-B1 123.45', null, '43-B1 123.45'),
      ('43A-123.45', null, '43A-123.45'),
    ]) {
      test('$raw ($type) → $expected', () {
        expect(normalizePlate(raw, type), expected);
      });
    }
  });

  group('normalizePlate không hợp lệ → null', () {
    for (final (raw, type) in [
      ('', 'CAR'),
      ('   ', null),
      ('ABC', 'CAR'),
      ('43A-123.456', 'CAR'),
      ('43A-123', 'CAR'),
      ('4A-123.45', 'CAR'),
      ('00A-123.45', 'CAR'),
      ('43ABC-123.45', 'CAR'),
      ('43A/123.45', 'CAR'),
      ('43A-123.45 43A-123.45 43A', 'CAR'),
      ('43-B1 123.45', 'CAR'),
      ('43A-123.45', 'MOTORBIKE'),
    ]) {
      test('"$raw" ($type)', () {
        expect(normalizePlate(raw, type), isNull);
      });
    }
  });

  test('plateError nêu ví dụ đúng theo loại xe', () {
    expect(plateError('43A-123', 'CAR'), contains('43A-123.45'));
    expect(plateError('43A-123.45', 'MOTORBIKE'), contains('43-B1 123.45'));
    expect(plateError('', 'CAR'), 'Vui lòng nhập biển số xe.');
    expect(plateError('43A-123.45', 'CAR'), isNull);
  });
}
