const vietnamOffset = Duration(hours: 7);
const chargingSlot = Duration(minutes: 15);
const quickChargeStay = Duration(hours: 2);
const defaultSocTarget = 80;

DateTime floorToChargingSlot(DateTime instant) {
  final t = instant.toUtc();
  return DateTime.utc(
    t.year,
    t.month,
    t.day,
    t.hour,
    t.minute - t.minute % chargingSlot.inMinutes,
  );
}

DateTime quickChargeArrival(DateTime now) =>
    floorToChargingSlot(now).add(chargingSlot);

DateTime quickChargeDeparture(DateTime now) =>
    quickChargeArrival(now).add(quickChargeStay);

int vehicleSocTarget(Map<String, dynamic>? user) {
  final vehicles = user?['vehicles'];
  if (vehicles is! List) return defaultSocTarget;
  final list = vehicles.whereType<Map>().toList();
  if (list.isEmpty) return defaultSocTarget;
  final vehicle = list.firstWhere(
    (v) => v['is_default'] == true,
    orElse: () => list.first,
  );
  return (vehicle['default_soc_target'] as num?)?.round() ?? defaultSocTarget;
}

/// Vietnam calendar and clock fields, independent of the device time zone.
DateTime vietnamWallTime(DateTime instant) =>
    instant.toUtc().add(vietnamOffset);

String formatVietnamTime(DateTime instant) {
  final time = vietnamWallTime(instant);
  return '${_twoDigits(time.hour)}:${_twoDigits(time.minute)}';
}

String formatChargingDate(DateTime date) =>
    '${_twoDigits(date.day)}/${_twoDigits(date.month)}/${date.year}';

/// ISO 8601 in Vietnam time with an explicit offset, e.g.
/// `2026-12-10T17:30:00+07:00`, as the API expects.
String formatVietnamIso(DateTime instant) {
  final t = vietnamWallTime(instant);
  return '${t.year}-${_twoDigits(t.month)}-${_twoDigits(t.day)}'
      'T${_twoDigits(t.hour)}:${_twoDigits(t.minute)}:'
      '${_twoDigits(t.second)}+07:00';
}

String _twoDigits(int value) => value.toString().padLeft(2, '0');
