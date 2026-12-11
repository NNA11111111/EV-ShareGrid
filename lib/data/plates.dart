/// Early check of Vietnamese licence plates, mirroring `backend/plates.py`
/// (ticket 14). The backend still decides and returns the stored form, so
/// screens should display `plate_number` from the response.
library;

const _province = r'(1[1-9]|[2-9]\d)';
final _car = RegExp(
  '^$_province([A-Z]{1,2})[- ]?(?:(\\d{3})\\.?(\\d{2})|(\\d{4}))\$',
);
final _motorbike = RegExp(
  '^$_province[- ]?([A-Z][A-Z0-9])[- ]?(?:(\\d{3})\\.?(\\d{2})|(\\d{4}))\$',
);

const _carExamples = 'Ô tô: 43A-123.45 hoặc 43A-1234';
const _motorbikeExamples = 'Xe máy: 43-B1 123.45 hoặc 43-B1 1234';

String _clean(String raw) => raw
    .toUpperCase()
    .replaceAll(RegExp('[‐-―−]'), '-')
    .replaceAll(RegExp(r'\s+'), ' ')
    .trim()
    .replaceAllMapped(RegExp(r'\s*([-.])\s*'), (match) => match[1]!);

String _format(RegExpMatch match, {required bool car}) {
  final province = match[1];
  final series = match[2];
  final number = match[3] != null ? '${match[3]}.${match[4]}' : match[5];
  return car ? '$province$series-$number' : '$province-$series $number';
}

/// Stored form of [raw] for [vehicleType] (`CAR`, `MOTORBIKE`, or null to try
/// car first, then motorbike); null when the plate is invalid.
String? normalizePlate(String raw, String? vehicleType) {
  if (raw.trim().isEmpty) return null;
  final text = _clean(raw);
  if (vehicleType == null || vehicleType == 'CAR') {
    final match = _car.firstMatch(text);
    if (match != null) return _format(match, car: true);
  }
  if (vehicleType == null || vehicleType == 'MOTORBIKE') {
    final match = _motorbike.firstMatch(text);
    if (match != null) return _format(match, car: false);
  }
  return null;
}

/// Vietnamese validation message for a form field, or null when valid.
String? plateError(String raw, String? vehicleType) {
  if (raw.trim().isEmpty) return 'Vui lòng nhập biển số xe.';
  if (normalizePlate(raw, vehicleType) != null) return null;
  final (label, examples) = switch (vehicleType) {
    'CAR' => ('ô tô', _carExamples),
    'MOTORBIKE' => ('xe máy', _motorbikeExamples),
    _ => ('xe', '$_carExamples; $_motorbikeExamples'),
  };
  return 'Biển số $label không hợp lệ. Ví dụ đúng: $examples.';
}
