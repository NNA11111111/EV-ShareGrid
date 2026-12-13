import 'dart:async';

import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../theme.dart';
import '../../widgets/api_content.dart';
import '../../widgets/common.dart';
import '../../widgets/glass.dart';

enum SessionFilter {
  all('Tất cả'),
  charging('Đang sạc'),
  upcoming('Sắp tới'),
  completed('Hoàn tất');

  const SessionFilter(this.label);
  final String label;
}

class SessionsScreen extends StatefulWidget {
  const SessionsScreen({super.key, this.client});

  final ApiClient? client;

  @override
  State<SessionsScreen> createState() => _SessionsScreenState();
}

class _SessionsScreenState extends State<SessionsScreen> {
  ApiClient get _api => widget.client ?? apiClient;
  late var _requests = _api.role == 'USER' ? _api.getMyRequests() : null;
  final _busy = <int>{};
  final _responses = <int, Map<String, dynamic>>{};
  final _progress = <int, Future<Map<String, dynamic>>>{};
  SessionFilter _filter = SessionFilter.all;
  Object? _error;
  String? _notice;
  Timer? _poll;

  @override
  void initState() {
    super.initState();
    // Progress is a schedule-based estimate; refresh it while charging.
    _poll = Timer.periodic(const Duration(seconds: 30), (_) {
      if (_progress.isNotEmpty) setState(_progress.clear);
    });
  }

  @override
  void dispose() {
    _poll?.cancel();
    super.dispose();
  }

  /// The reloaded list is the source of truth; an action response only
  /// bridges the moment before the list comes back.
  String _status(Map<String, dynamic> row) {
    final id = (row['request_id'] as num?)?.toInt();
    return (row['status'] ?? _responses[id]?['status'] ?? '')
        .toString()
        .toUpperCase();
  }

  Future<void> _act(
    int id,
    Future<Map<String, dynamic>> Function() action, {
    String Function(Map<String, dynamic>)? notice,
  }) async {
    setState(() {
      _busy.add(id);
      _error = null;
      _notice = null;
    });
    try {
      final result = await action();
      if (mounted) {
        setState(() {
          _responses[id] = {...?_responses[id], ...result};
          _notice = notice?.call(result);
        });
      }
    } catch (error) {
      if (mounted) setState(() => _error = error);
    } finally {
      if (mounted) {
        setState(() {
          _busy.remove(id);
          _progress.remove(id);
          _requests = _api.role == 'USER' ? _api.getMyRequests() : null;
        });
      }
    }
  }

  Future<void> _checkIn(int id) => _act(id, () => _api.checkinRequest(id));

  Future<void> _end(int id, {required bool stop}) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(stop ? 'Dừng sạc?' : 'Hoàn tất sạc?'),
        content: Text(
          stop
              ? 'Phiên #$id kết thúc ngay; các slot còn lại được nhả cho xe '
                    'khác và cụm được tối ưu lại. Không thể hoàn tác.'
              : 'Phiên #$id được đóng với lượng điện đã nạp tới lúc này. '
                    'Không thể hoàn tác.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Quay lại'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: Text(stop ? 'Dừng sạc' : 'Hoàn tất sạc'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    await _act(
      id,
      () => stop ? _api.stopRequest(id) : _api.completeRequest(id),
      notice: (result) => [
        'Phiên #$id đã kết thúc',
        if (result['energy_kwh'] case final num kwh)
          'đã nạp ${vnDec(kwh)} kWh (Mô phỏng)',
        if (result['job_id'] != null) 'cụm đang được tối ưu lại',
      ].join(' · '),
    );
  }

  Future<void> _reportLate(int id, {num? committedKwh}) async {
    final minutes = await showDialog<int>(
      context: context,
      builder: (context) => SimpleDialog(
        title: const Text('Báo đến trễ'),
        children: [
          const Padding(
            padding: EdgeInsets.fromLTRB(24, 0, 24, 8),
            child: Text(
              'Giờ đến mới = giờ đã đặt + số phút trễ. Lịch của cụm sẽ được '
              'tối ưu lại.',
            ),
          ),
          if (committedKwh != null)
            Padding(
              key: const ValueKey('late-commitment-warning'),
              padding: const EdgeInsets.fromLTRB(24, 0, 24, 8),
              child: Text(
                'Lịch này đang được cam kết cấp ${vnDec(committedKwh, (committedKwh * 10) % 1 == 0 ? 1 : 2)} kWh. '
                'Báo đến trễ sẽ bỏ cam kết đó; lịch mới có thể cấp ít điện hơn.',
                style: const TextStyle(color: AppColors.red),
              ),
            ),
          for (final value in const [15, 30, 45, 60])
            SimpleDialogOption(
              onPressed: () => Navigator.pop(context, value),
              child: Text('Trễ $value phút'),
            ),
        ],
      ),
    );
    if (minutes == null || !mounted) return;
    await _act(
      id,
      () => _api.reportLate(id, delayMinutes: minutes),
      notice: (result) => [
        'Đã báo đến trễ #$id',
        if (DateTime.tryParse(result['arrival_time']?.toString() ?? '')
            case final arrival?)
          'giờ đến mới ${formatVietnamTime(arrival)}',
        if (result['job_id'] != null) 'cụm đang được tối ưu lại',
      ].join(' · '),
    );
  }

  String _time(Object? value) {
    final time = DateTime.tryParse(value?.toString() ?? '');
    return time == null
        ? '—'
        : '${formatChargingDate(vietnamWallTime(time))} · ${formatVietnamTime(time)}';
  }

  bool _filterMatches(Map<String, dynamic> row) {
    final status = _status(row);
    return switch (_filter) {
      SessionFilter.all => true,
      SessionFilter.charging => status == 'CHARGING' || status == 'IN_PROGRESS',
      SessionFilter.upcoming =>
        status == 'SCHEDULED' || status == 'CONFIRMED' || status == 'PENDING',
      SessionFilter.completed =>
        status == 'DONE' ||
            status == 'COMPLETED' ||
            status == 'CANCELLED' ||
            status == 'FAILED' ||
            status == 'NO_SHOW',
    };
  }

  Color _statusBg(String status) {
    switch (status.toUpperCase()) {
      case 'CONFIRMED':
      case 'DONE':
      case 'COMPLETED':
        return AppColors.successBg;
      case 'CHARGING':
      case 'IN_PROGRESS':
        return AppColors.sky100;
      case 'SCHEDULED':
      case 'PENDING':
        return AppColors.warningBg;
      case 'CANCELLED':
      case 'FAILED':
      case 'NO_SHOW':
        return AppColors.redBg;
      default:
        return AppColors.neutralBg;
    }
  }

  Color _statusFg(String status) {
    switch (status.toUpperCase()) {
      case 'CONFIRMED':
      case 'DONE':
      case 'COMPLETED':
        return AppColors.success;
      case 'CHARGING':
      case 'IN_PROGRESS':
        return AppColors.blue;
      case 'SCHEDULED':
      case 'PENDING':
        return AppColors.warning;
      case 'CANCELLED':
      case 'FAILED':
      case 'NO_SHOW':
        return AppColors.red;
      default:
        return AppColors.navy;
    }
  }

  @override
  Widget build(BuildContext context) => UserScaffold(
    tab: UserTab.bookings,
    showSimulationTag: false,
    children: [
      Text('Lịch đặt của tôi', style: AppFonts.display(size: 26)),
      if (_error != null) ApiErrorCard(error: _error!),
      if (_notice != null) AppCard(child: BoldText(_notice!, size: 13)),
      if (_requests == null)
        const SignInCard('Đăng nhập để xem lịch sạc.')
      else
        FutureBuilder<List<Map<String, dynamic>>>(
          future: _requests,
          builder: (context, snapshot) {
            if (snapshot.hasError) {
              return ApiErrorCard(
                error: snapshot.error!,
                onRetry: () {
                  final requests = _api.getMyRequests();
                  setState(() {
                    _requests = requests;
                  });
                },
              );
            }
            final list = snapshot.data;
            if (list == null) return const LinearProgressIndicator();

            final filtered = list.where(_filterMatches).toList();

            return Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                SingleChildScrollView(
                  scrollDirection: Axis.horizontal,
                  child: Row(
                    children: [
                      for (final filter in SessionFilter.values)
                        Padding(
                          padding: const EdgeInsets.only(right: 8),
                          child: FilterChip(
                            label: Text(filter.label),
                            selected: _filter == filter,
                            selectedColor: AppColors.sky200,
                            checkmarkColor: AppColors.blue,
                            labelStyle: AppFonts.body(
                              size: 13,
                              weight: _filter == filter
                                  ? FontWeight.w600
                                  : FontWeight.w400,
                              color: _filter == filter
                                  ? AppColors.blue800
                                  : AppColors.body,
                            ),
                            onSelected: (_) => setState(() => _filter = filter),
                          ),
                        ),
                    ],
                  ),
                ),
                const Gap(12),
                if (filtered.isEmpty)
                  SizedBox(
                    width: double.infinity,
                    child: AppCard(
                      child: Center(
                        child: Padding(
                          padding: const EdgeInsets.symmetric(vertical: 24),
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              const Icon(
                                Icons.calendar_today_outlined,
                                size: 40,
                                color: AppColors.muted,
                              ),
                              const Gap(12),
                              const BoldText('Chưa có lịch sạc.', size: 15),
                              const Gap(4),
                              MutedText(
                                _filter == SessionFilter.all
                                    ? 'Bạn chưa có yêu cầu sạc nào được tạo.'
                                    : 'Không có yêu cầu nào ở trạng thái "${_filter.label}".',
                                size: 13,
                              ),
                              const Gap(16),
                              AppButton(
                                label: 'Đặt lịch sạc mới',
                                radius: 999,
                                fontSize: 13,
                                onPressed: () => context.go('/booking'),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  )
                else
                  for (final row in filtered)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 12),
                      child: _booking(row),
                    ),
              ],
            );
          },
        ),
    ],
  );

  Widget _booking(Map<String, dynamic> row) {
    final id = (row['request_id'] as num).toInt();
    final response = _responses[id];
    final status = _status(row);
    final busy = _busy.contains(id);
    final canCheckIn = status == 'SCHEDULED' || status == 'CONFIRMED';
    final canReportLate = canCheckIn || status == 'PENDING';
    final charging = status == 'CHARGING';
    final hasPortOrSession =
        row['port_code'] != null ||
        row['port_id'] != null ||
        response?['session_id'] != null;
    final hasEnergyOrCost =
        row['energy_needed_kwh'] != null || row['estimated_cost_vnd'] != null;

    return SizedBox(
      width: double.infinity,
      child: AppCard(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            // Hàng 1: Tên trạm bên trái + Pill trạng thái bên phải
            Row(
              children: [
                Expanded(
                  child: BoldText(
                    '#$id · ${row['station_name'] ?? 'Trạm sạc'}',
                    size: 15,
                    maxLines: 1,
                  ),
                ),
                const Gap(8),
                Pill(
                  requestStatusLabel(status),
                  bg: _statusBg(status),
                  fg: _statusFg(status),
                ),
              ],
            ),
            const Gap(10),
            // Hàng 2: Thời gian Đến - Rời kèm icon, cổng/phiên sạc, năng lượng/chi phí
            Container(
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: AppColors.bg,
                borderRadius: BorderRadius.circular(8),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      const Icon(
                        Icons.access_time_rounded,
                        size: 15,
                        color: AppColors.blue,
                      ),
                      const Gap(6),
                      Expanded(
                        child: Text(
                          'Đến ${_time(row['arrival_time'])}  —  Rời ${_time(row['departure_time'])}',
                          style: AppFonts.body(size: 12, color: AppColors.navy),
                        ),
                      ),
                    ],
                  ),
                  if (hasPortOrSession) ...[
                    const Gap(6),
                    Row(
                      children: [
                        const Icon(
                          Icons.ev_station_outlined,
                          size: 15,
                          color: AppColors.muted,
                        ),
                        const Gap(6),
                        Expanded(
                          child: Text(
                            [
                              if (row['port_code'] != null ||
                                  row['port_id'] != null)
                                'Cổng ${row['port_code'] ?? row['port_id']}',
                              if (response?['session_id']
                                  case final num session)
                                'Phiên sạc #$session',
                            ].join(' · '),
                            style: AppFonts.body(
                              size: 12,
                              color: AppColors.body,
                            ),
                          ),
                        ),
                      ],
                    ),
                  ],
                  if (hasEnergyOrCost) ...[
                    const Gap(6),
                    Row(
                      children: [
                        const Icon(
                          Icons.bolt_outlined,
                          size: 15,
                          color: AppColors.muted,
                        ),
                        const Gap(6),
                        Expanded(
                          child: Text(
                            [
                              if (row['energy_needed_kwh'] != null)
                                'Nhu cầu: ${row['energy_needed_kwh']} kWh',
                              if (row['estimated_cost_vnd'] != null)
                                'Chi phí: ${formatVnd(row['estimated_cost_vnd'] as num)}',
                            ].join(' · '),
                            style: AppFonts.body(
                              size: 12,
                              color: AppColors.body,
                            ),
                          ),
                        ),
                      ],
                    ),
                  ],
                ],
              ),
            ),
            if (charging) ...[const Gap(10), _progressPanel(id)],
            const Gap(12),
            // Hàng 3: Cụm nút hành động căn đều ngang nhau
            Row(
              children: [
                Expanded(
                  child: AppButton(
                    label: 'Xem lịch sạc',
                    kind: canCheckIn || charging
                        ? AppButtonKind.outline
                        : AppButtonKind.primary,
                    radius: 999,
                    fontSize: 13,
                    onPressed: () => context.go('/schedule?requestId=$id'),
                  ),
                ),
                if (canCheckIn) ...[
                  const Gap(10),
                  Expanded(
                    child: AppButton(
                      label: busy ? 'Đang check-in…' : 'Check-in tại trạm',
                      radius: 999,
                      fontSize: 13,
                      onPressed: busy ? null : () => _checkIn(id),
                    ),
                  ),
                ],
              ],
            ),
            if (charging) ...[
              const Gap(10),
              Row(
                children: [
                  Expanded(
                    child: AppButton(
                      label: 'Dừng sạc',
                      kind: AppButtonKind.outline,
                      radius: 999,
                      fontSize: 13,
                      onPressed: busy ? null : () => _end(id, stop: true),
                    ),
                  ),
                  const Gap(10),
                  Expanded(
                    child: AppButton(
                      label: 'Hoàn tất sạc',
                      radius: 999,
                      fontSize: 13,
                      onPressed: busy ? null : () => _end(id, stop: false),
                    ),
                  ),
                ],
              ),
            ],
            if (canReportLate)
              Align(
                alignment: Alignment.centerLeft,
                child: TextButton.icon(
                  onPressed: busy
                      ? null
                      : () => _reportLate(
                          id,
                          committedKwh: row['committed_kwh'] as num?,
                        ),
                  icon: const Icon(Icons.schedule_outlined, size: 16),
                  label: const Text('Báo đến trễ'),
                ),
              ),
          ],
        ),
      ),
    );
  }

  /// Live numbers come from `GET /progress`, an estimate from the committed
  /// schedule (no telemetry), so they always carry the "Mô phỏng" label.
  Widget _progressPanel(int id) => FutureBuilder<Map<String, dynamic>>(
    future: _progress.putIfAbsent(id, () => _api.getRequestProgress(id)),
    builder: (context, snapshot) {
      if (snapshot.hasError) {
        return ApiErrorCard(
          error: snapshot.error!,
          onRetry: () => setState(() => _progress.remove(id)),
        );
      }
      final progress = snapshot.data;
      if (progress == null) return const LinearProgressIndicator();
      final soc = progress['soc_estimated'];
      final target = progress['soc_target'];
      final delivered = progress['energy_delivered_kwh'];
      final minutes = progress['time_remaining_minutes'];
      return Container(
        padding: const EdgeInsets.all(10),
        decoration: BoxDecoration(
          color: AppColors.sky100,
          borderRadius: BorderRadius.circular(8),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                const Expanded(child: BoldText('Tiến độ phiên sạc', size: 13)),
                if (progress['is_simulated'] != false) Pill.warning('Mô phỏng'),
              ],
            ),
            const Gap(6),
            if (soc is num)
              Text(
                target is num
                    ? 'Pin ~${soc.round()}% / ${target.round()}%'
                    : 'Pin ~${soc.round()}%',
                style: AppFonts.body(size: 13, color: AppColors.navy),
              ),
            if (soc is num && target is num && target > 0) ...[
              const Gap(4),
              LinearProgressIndicator(
                value: (soc / target).clamp(0, 1).toDouble(),
              ),
            ],
            const Gap(6),
            Wrap(
              spacing: 12,
              children: [
                if (delivered is num)
                  MutedText('Đã nạp ${vnDec(delivered)} kWh', size: 12),
                if (minutes is num)
                  MutedText('Còn ${minutes.round()} phút', size: 12),
                if (progress['port_code'] case final Object port)
                  MutedText('Cổng $port', size: 12),
              ],
            ),
          ],
        ),
      );
    },
  );
}

/// Vietnamese label for a `charging_request.status`.
String requestStatusLabel(String status) => switch (status.toUpperCase()) {
  'PENDING' => 'Chờ xếp lịch',
  'SCHEDULED' => 'Đã xếp lịch',
  'CONFIRMED' => 'Đã xác nhận',
  'CHARGING' => 'Đang sạc',
  'DONE' || 'COMPLETED' => 'Hoàn tất',
  'CANCELLED' => 'Đã hủy',
  'FAILED' => 'Thất bại',
  'NO_SHOW' => 'Không đến',
  '' => '—',
  final other => other,
};
