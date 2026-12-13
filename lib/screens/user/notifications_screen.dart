import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../data/notification_feed.dart';
import '../../theme.dart';
import '../../widgets/api_content.dart';
import '../../widgets/common.dart';
import '../../widgets/glass.dart';

class NotificationsScreen extends StatefulWidget {
  const NotificationsScreen({super.key, this.client});

  final ApiClient? client;

  @override
  State<NotificationsScreen> createState() => _NotificationsScreenState();
}

class _NotificationsScreenState extends State<NotificationsScreen> {
  ApiClient get _api => widget.client ?? apiClient;
  late final _feed = NotificationFeed(_api)..start();
  // Realtime only while the screen is visible (EV-K06).
  late final _lifecycle = AppLifecycleListener(
    onHide: _feed.stop,
    onShow: _feed.start,
  );
  final _marking = <int>{};
  Object? _actionError;

  @override
  void initState() {
    super.initState();
    _lifecycle;
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    _feed.dispose();
    super.dispose();
  }

  Future<void> _markRead(int id) async {
    setState(() {
      _marking.add(id);
      _actionError = null;
    });
    try {
      await _feed.markRead(id);
    } catch (error) {
      if (mounted) setState(() => _actionError = error);
    } finally {
      if (mounted) setState(() => _marking.remove(id));
    }
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _feed,
    builder: (context, _) => UserScaffold(
      showSimulationTag: false,
      children: [
        MobileHeader(title: 'Thông báo', onBack: () => context.go('/home')),
        if (_api.accessToken == null)
          const SignInCard('Đăng nhập để xem thông báo.')
        else ...[
          _status(),
          if (_feed.error != null)
            ApiErrorCard(error: _feed.error!, onRetry: _feed.refresh)
          else if (!_feed.loaded)
            const LinearProgressIndicator()
          else if (_feed.items.isEmpty)
            const AppCard(child: MutedText('Chưa có thông báo.')),
          for (final item in _feed.items) _notification(item),
        ],
        if (_actionError != null) ApiErrorCard(error: _actionError!),
      ],
    ),
  );

  Widget _status() {
    final unread = _feed.unreadCount;
    return Wrap(
      spacing: 8,
      runSpacing: 6,
      children: [
        if (unread > 0) Pill('$unread chưa đọc'),
        switch (_feed.mode) {
          NotificationFeedMode.live => Pill.success('Cập nhật trực tiếp'),
          NotificationFeedMode.polling => Pill.warning(
            'Mất kết nối trực tiếp · tự tải lại định kỳ',
          ),
          NotificationFeedMode.idle => const SizedBox.shrink(),
        },
      ],
    );
  }

  Widget _notification(Map<String, dynamic> item) {
    final id = (item['notif_id'] as num?)?.toInt();
    final requestId = (item['request_id'] as num?)?.toInt();
    final timestamp = DateTime.tryParse(item['created_at']?.toString() ?? '');
    final payload = item['payload'];
    return AppCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          BoldText(item['title']?.toString() ?? 'Thông báo'),
          if (timestamp != null)
            MutedText(
              '${formatChargingDate(vietnamWallTime(timestamp))} · ${formatVietnamTime(timestamp)}',
              size: 12,
            ),
          const Gap(6),
          Text(item['body']?.toString() ?? '', style: AppFonts.body(size: 14)),
          if (payload is Map && payload['kind'] == 'SCHEDULE_DIFF')
            _ScheduleDiff(Map<String, dynamic>.from(payload), timestamp),
          Wrap(
            children: [
              if (requestId != null && _api.role == 'USER')
                TextButton(
                  onPressed: () => context.go('/schedule?requestId=$requestId'),
                  child: const Text('Xem lịch sạc'),
                ),
              if (id != null && item['read_at'] == null)
                TextButton(
                  onPressed: _marking.contains(id) ? null : () => _markRead(id),
                  child: const Text('Đánh dấu đã đọc'),
                ),
            ],
          ),
        ],
      ),
    );
  }
}

/// Old → new port and time window of one schedule change (ticket 15
/// `payload.kind == SCHEDULE_DIFF`).
class _ScheduleDiff extends StatelessWidget {
  const _ScheduleDiff(this.diff, this.sentAt);

  final Map<String, dynamic> diff;
  final DateTime? sentAt;

  @override
  Widget build(BuildContext context) {
    final reason = diff['reason'];
    final reasonText = reason is Map ? reason['message']?.toString() : null;
    final shortfall = diff['shortfall_kwh'];
    final oldShortfall = shortfall is Map ? shortfall['old'] as num? : null;
    final newShortfall = shortfall is Map ? shortfall['new'] as num? : null;
    final previous = diff['previous_version'];
    final version = diff['version'];
    return Container(
      margin: const EdgeInsets.only(top: 8),
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: AppColors.sky100,
        borderRadius: BorderRadius.circular(10),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (version != null)
            BoldText(
              previous == null
                  ? 'Phiên bản $version'
                  : 'Phiên bản $previous → $version',
              size: 13,
              color: AppColors.skyInk,
            ),
          _line('Trước: ${_side(diff['old'])}'),
          _line('Sau: ${_side(diff['new'])}'),
          if (reasonText != null && reasonText.isNotEmpty)
            _line('Lý do: $reasonText'),
          if (oldShortfall != null &&
              newShortfall != null &&
              oldShortfall != newShortfall)
            _line(
              'Điện còn thiếu: ${_kwh(oldShortfall)} → ${_kwh(newShortfall)} kWh',
            ),
        ],
      ),
    );
  }

  Widget _line(String text) => Padding(
    padding: const EdgeInsets.only(top: 4),
    child: Text(
      text,
      style: AppFonts.body(size: 13).copyWith(color: AppColors.skyInk),
    ),
  );

  String _side(Object? side) {
    final segments = side is Map ? side['segments'] : null;
    if (segments is! List || segments.isEmpty) return 'không còn slot nào';
    return segments.whereType<Map>().map(_segment).join(', ');
  }

  String _segment(Map segment) {
    final start = DateTime.tryParse(segment['start']?.toString() ?? '');
    final end = DateTime.tryParse(segment['end']?.toString() ?? '');
    final port = 'cổng ${segment['port_code'] ?? '—'}';
    if (start == null || end == null) return port;
    final day = vietnamWallTime(start);
    final sentDay = sentAt == null ? null : vietnamWallTime(sentAt!);
    final otherDay =
        sentDay != null &&
        (day.day != sentDay.day ||
            day.month != sentDay.month ||
            day.year != sentDay.year);
    final date = otherDay
        ? ' (${day.day.toString().padLeft(2, '0')}/${day.month.toString().padLeft(2, '0')})'
        : '';
    return '$port · ${formatVietnamTime(start)}–${formatVietnamTime(end)}$date';
  }

  /// 0 → "0", 0.2 → "0,2", 1.25 → "1,25".
  static String _kwh(num value) => vnDec(
    value,
    value % 1 == 0
        ? 0
        : (value * 10) % 1 == 0
        ? 1
        : 2,
  );
}
