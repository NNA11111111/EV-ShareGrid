import 'package:flutter/material.dart';

import '../data/charging_time.dart';
import '../theme.dart';
import 'common.dart';
import 'portal_data.dart';

int comparePortCodes(String a, String b) {
  final pattern = RegExp(r'^(\D*)(\d+)(.*)$');
  final left = pattern.firstMatch(a);
  final right = pattern.firstMatch(b);
  if (left != null && right != null && left.group(1) == right.group(1)) {
    final byNumber = int.parse(
      left.group(2)!,
    ).compareTo(int.parse(right.group(2)!));
    if (byNumber != 0) return byNumber;
    return left.group(3)!.compareTo(right.group(3)!);
  }
  return a.compareTo(b);
}

class StationSlotGrid extends StatefulWidget {
  const StationSlotGrid({super.key, required this.ports, required this.slots});

  final List<PortalRow> ports;
  final List<PortalRow> slots;

  @override
  State<StationSlotGrid> createState() => _StationSlotGridState();
}

class _StationSlotGridState extends State<StationSlotGrid> {
  static const _cell = 26.0;
  static const _labelWidth = 56.0;
  DateTime? _day;

  static DateTime? _start(PortalRow slot) {
    final value = DateTime.tryParse('${slot['slot_start']}');
    return value == null ? null : vietnamWallTime(value);
  }

  static DateTime _date(DateTime wall) =>
      DateTime(wall.year, wall.month, wall.day);

  static String _portLabel(PortalRow slot) =>
      '${slot['port_code'] ?? '#${slot['port_id']}'}';

  List<DateTime> get _days {
    final days = <DateTime>{
      for (final slot in widget.slots)
        if (_start(slot) case final wall?) _date(wall),
    }.toList()..sort();
    return days;
  }

  DateTime? _defaultDay(List<DateTime> days) {
    if (days.isEmpty) return null;
    final today = _date(vietnamWallTime(DateTime.now()));
    return days.where((day) => !day.isBefore(today)).firstOrNull ?? days.last;
  }

  List<String> _portRows(List<PortalRow> daySlots) {
    final codes = <String>[
      for (final port in widget.ports)
        '${port['port_code'] ?? '#${port['port_id']}'}',
    ];
    for (final slot in daySlots) {
      final code = _portLabel(slot);
      if (!codes.contains(code)) codes.add(code);
    }
    return codes..sort(comparePortCodes);
  }

  @override
  Widget build(BuildContext context) {
    final days = _days;
    if (days.isEmpty) {
      return const MutedText('Trạm chưa có lịch được phân bổ.');
    }
    final day = days.contains(_day) ? _day! : _defaultDay(days)!;
    final daySlots = [
      for (final slot in widget.slots)
        if (_start(slot) case final wall? when _date(wall) == day) slot,
    ];
    final starts = [for (final slot in daySlots) _start(slot)!];
    final firstHour = starts
        .map((wall) => wall.hour)
        .reduce((a, b) => a < b ? a : b);
    final lastHour = starts
        .map((wall) => wall.hour)
        .reduce((a, b) => a > b ? a : b);
    final columns = (lastHour - firstHour + 1) * 4;
    final rows = _portRows(daySlots);
    final byCell = <(String, int), PortalRow>{
      for (final slot in daySlots)
        (
          _portLabel(slot),
          (_start(slot)!.hour - firstHour) * 4 + _start(slot)!.minute ~/ 15,
        ): slot,
    };
    final maxKw = daySlots.fold<double>(1, (max, slot) {
      final kw = (slot['power_kw'] as num?)?.toDouble() ?? 0;
      return kw > max ? kw : max;
    });

    Widget cell(String port, int column) {
      final slot = byCell[(port, column)];
      final kw = (slot?['power_kw'] as num?)?.toDouble() ?? 0;
      final box = Container(
        key: ValueKey('grid-$port-$column'),
        width: _cell,
        height: _cell,
        margin: const EdgeInsets.all(1),
        decoration: BoxDecoration(
          color: slot == null
              ? AppColors.bg
              : Color.lerp(AppColors.sky200, AppColors.blue, kw / maxKw),
          borderRadius: BorderRadius.circular(4),
        ),
      );
      if (slot == null) return box;
      return Tooltip(
        message:
            'Cổng $port · yêu cầu #${slot['request_id']} · '
            '${vnDec(kw, kw % 1 == 0 ? 0 : 1)} kW',
        child: box,
      );
    }

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Wrap(
          spacing: 6,
          runSpacing: 6,
          children: [
            for (final option in days)
              ChoiceChip(
                label: Text(formatChargingDate(option)),
                selected: option == day,
                onSelected: (_) => setState(() => _day = option),
              ),
          ],
        ),
        const Gap(10),
        SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  const SizedBox(width: _labelWidth),
                  for (var hour = firstHour; hour <= lastHour; hour++)
                    SizedBox(
                      width: (_cell + 2) * 4,
                      child: MutedText(
                        '${hour.toString().padLeft(2, '0')}:00',
                        size: 11,
                      ),
                    ),
                ],
              ),
              for (final port in rows)
                Row(
                  children: [
                    SizedBox(
                      width: _labelWidth,
                      child: BoldText(port, size: 13),
                    ),
                    for (var column = 0; column < columns; column++)
                      cell(port, column),
                  ],
                ),
            ],
          ),
        ),
        const Gap(6),
        const MutedText(
          'Mỗi ô là một slot 15 phút; màu đậm hơn là công suất cao hơn. '
          'Chạm hoặc rê chuột vào ô để xem yêu cầu.',
          size: 12,
        ),
      ],
    );
  }
}
