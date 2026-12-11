import 'package:flutter/material.dart';

import '../../data/charging_time.dart';

/// Answer of [ServiceStatusDialog].
class ServiceChange {
  const ServiceChange(this.backIn);

  /// Time until the port/station is expected back; null when unknown or
  /// when it is being put back into service.
  final Duration? backIn;
}

/// Asks before a port or a whole station changes status, because it
/// re-optimizes the whole cluster. Taking it out of service may also give
/// the expected time it comes back.
class ServiceStatusDialog extends StatefulWidget {
  const ServiceStatusDialog({
    super.key,
    required this.title,
    required this.message,
    required this.askBackIn,
  });

  final String title;
  final String message;
  final bool askBackIn;

  @override
  State<ServiceStatusDialog> createState() => _ServiceStatusDialogState();
}

class _ServiceStatusDialogState extends State<ServiceStatusDialog> {
  static const _backIn = <String, Duration?>{
    'Chưa rõ': null,
    'Sau 1 giờ': Duration(hours: 1),
    'Sau 2 giờ': Duration(hours: 2),
    'Sau 4 giờ': Duration(hours: 4),
    'Sau 1 ngày': Duration(days: 1),
  };
  String _choice = _backIn.keys.first;

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text(widget.title),
    content: SizedBox(
      width: 380,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(widget.message),
          if (widget.askBackIn) ...[
            const SizedBox(height: 12),
            DropdownButtonFormField<String>(
              initialValue: _choice,
              isExpanded: true,
              decoration: const InputDecoration(
                labelText: 'Dự kiến hoạt động lại',
              ),
              items: [
                for (final label in _backIn.keys)
                  DropdownMenuItem(value: label, child: Text(label)),
              ],
              onChanged: (value) {
                if (value != null) setState(() => _choice = value);
              },
            ),
          ],
        ],
      ),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('Quay lại'),
      ),
      FilledButton(
        onPressed: () => Navigator.pop(
          context,
          ServiceChange(widget.askBackIn ? _backIn[_choice] : null),
        ),
        child: const Text('Xác nhận'),
      ),
    ],
  );
}

/// "Dự kiến hoạt động lại HH:MM dd/MM/yyyy" from an `expected_back_at`.
String? expectedBackLabel(Object? raw) {
  final instant = raw is String ? DateTime.tryParse(raw) : null;
  if (instant == null) return null;
  return 'Dự kiến hoạt động lại ${formatVietnamTime(instant)} '
      '${formatChargingDate(vietnamWallTime(instant))}';
}

/// Vietnamese label for a `port.status`.
String portStatusLabel(String status) => switch (status) {
  'ACTIVE' => 'Hoạt động',
  'MAINTENANCE' => 'Bảo trì',
  'OFFLINE' => 'Ngừng hoạt động',
  final other => other,
};
