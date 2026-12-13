import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../data/models.dart';
import '../../theme.dart';
import '../../widgets/charts.dart';
import '../../widgets/common.dart';
import '../../widgets/glass.dart';

/// U6 – Hiển thị lịch và KPI nhận trực tiếp từ API đặt lịch.
class ScheduleResultScreen extends StatefulWidget {
  const ScheduleResultScreen({
    super.key,
    this.bookingResult,
    this.requestId,
    this.client,
  });

  final Map<String, dynamic>? bookingResult;
  final int? requestId;
  final ApiClient? client;

  @override
  State<ScheduleResultScreen> createState() => _ScheduleResultScreenState();
}

class _ScheduleResultScreenState extends State<ScheduleResultScreen> {
  ApiClient get _api => widget.client ?? apiClient;
  Map<String, dynamic>? _schedule;
  bool _loading = false;
  bool _working = false;
  String? _error;
  String? _actionError;
  String? _confirmedStatus;

  /// `committed_kwh`/`commit_until` from `POST /confirm` (ticket 16), shown
  /// at once without reloading the schedule.
  Map<String, dynamic> _commitment = const {};
  int? _latestRequestId;

  int? get _requestId {
    final value = widget.bookingResult?['request_id'];
    return widget.requestId ??
        (value is num
            ? value.toInt()
            : int.tryParse(value?.toString() ?? '')) ??
        _api.lastRequestId ??
        _latestRequestId;
  }

  @override
  void initState() {
    super.initState();
    if (_requestId case final id?) {
      _loadSchedule(id);
    } else if (_api.role == 'USER') {
      _loadLatest();
    }
  }

  Future<void> _loadLatest() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final latest = (await _api.getMyRequests(limit: 1)).firstOrNull;
      if (!mounted) return;
      final id = (latest?['request_id'] as num?)?.toInt();
      setState(() => _latestRequestId = id);
      if (id != null) await _loadSchedule(id);
    } catch (error) {
      if (mounted) setState(() => _error = _errorMessage(error));
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _loadSchedule(int requestId) async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final schedule = await _api.getRequestSchedule(requestId);
      if (mounted) {
        setState(() {
          _schedule = schedule;
          _confirmedStatus = null;
          _commitment = const {};
        });
      }
    } catch (error) {
      if (mounted) setState(() => _error = _errorMessage(error));
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  String _errorMessage(Object error) => error is ApiException
      ? error.userMessage
      : 'Không thể tải lịch từ máy chủ: $error';

  Map<String, dynamic> get _data {
    final root = _schedule ?? const <String, dynamic>{};
    final nested = root['data'];
    return nested is Map ? Map<String, dynamic>.from(nested) : root;
  }

  Map<String, dynamic> get _summary {
    final root = _data;
    final summary = root['summary'] ?? root['request_result'];
    final result =
        widget.bookingResult ??
        (_requestId == _api.lastRequestId ? _api.lastBooking : null) ??
        const <String, dynamic>{};
    return {
      ...result,
      if (summary is Map) ...Map<String, dynamic>.from(summary),
      ...root,
      ..._commitment,
    };
  }

  List<Map<String, dynamic>> get _slotRows {
    final root = _data;
    final raw = root['slots'] ?? root['schedules'] ?? root['schedule'];
    if (raw is! List) return const [];
    return raw.whereType<Map>().map(Map<String, dynamic>.from).toList()
      ..sort((a, b) => _slotTime(a).compareTo(_slotTime(b)));
  }

  DateTime _slotTime(Map<String, dynamic> slot) =>
      DateTime.tryParse(
        (slot['slot_start'] ?? slot['start_time'] ?? slot['start'])
                ?.toString() ??
            '',
      ) ??
      DateTime.fromMillisecondsSinceEpoch(0);

  double _power(Map<String, dynamic> slot) =>
      ((slot['power_kw'] ?? slot['allocated_kw'] ?? slot['kw']) as num?)
          ?.toDouble() ??
      0;

  /// Giờ trong ngày theo giờ Việt Nam (08:15 → 8.25), không theo múi giờ máy.
  static double _vietnamHour(DateTime instant) {
    final wall = vietnamWallTime(instant);
    return wall.hour + wall.minute / 60.0;
  }

  List<ScheduleSlot> get _chartSlots {
    final rows = _slotRows;
    if (rows.isEmpty) return const [];
    final first = _slotTime(rows.first);
    final firstHour = _vietnamHour(first);
    return [
      for (final row in rows)
        ScheduleSlot(
          firstHour + (_slotTime(row).difference(first).inMinutes / 60.0),
          _power(row),
        ),
    ];
  }

  /// Dải giá dưới Gantt: gộp các slot liền nhau cùng `tariff_tier` của API.
  List<TariffWindow> get _tariffBands {
    final rows = _slotRows;
    final chart = _chartSlots;
    final bands = <TariffWindow>[];
    for (var i = 0; i < rows.length; i++) {
      final band = _band(rows[i]['tariff_tier']?.toString());
      if (band == null) continue;
      final start = chart[i].start;
      final price = (rows[i]['unit_price_vnd'] as num?)?.round() ?? 0;
      final last = bands.lastOrNull;
      if (last != null && last.band == band && last.end == start) {
        bands[bands.length - 1] = TariffWindow(
          last.start,
          start + 0.25,
          band,
          last.price,
        );
      } else {
        bands.add(TariffWindow(start, start + 0.25, band, price));
      }
    }
    return bands;
  }

  static TariffBand? _band(String? tier) => switch (tier?.toUpperCase()) {
    'OFF_PEAK' => TariffBand.offPeak,
    'NORMAL' => TariffBand.normal,
    'PEAK' => TariffBand.peak,
    _ => null,
  };

  double get _chartStart {
    if (_slotRows.isEmpty) return 0;
    return _vietnamHour(_slotTime(_slotRows.first));
  }

  double get _chartEnd {
    if (_slotRows.isEmpty) return 24;
    final first = _slotTime(_slotRows.first);
    final last = _slotTime(_slotRows.last);
    final startHour = _vietnamHour(first);
    final durationHours = (last.difference(first).inMinutes / 60.0) + 0.25;
    return startHour + durationHours;
  }

  /// Version lịch hiện hành: lớn nhất trong các slot đang hoạt động.
  int? get _version {
    int? best = (_data['version'] as num?)?.toInt();
    for (final slot in _slotRows) {
      final value = (slot['version'] as num?)?.toInt();
      if (value != null && (best == null || value > best)) best = value;
    }
    return best;
  }

  double get _maxPower => _slotRows.fold<double>(
    1,
    (maxPower, slot) => _power(slot) > maxPower ? _power(slot) : maxPower,
  );

  String _fmtNumber(Object? value, {int fractionDigits = 2}) {
    if (value == null) return '—';
    if (value is num) return value.toStringAsFixed(fractionDigits);
    return value.toString();
  }

  /// Trường điền sẵn cho form đặt lại (không có endpoint "sửa request":
  /// đổi giờ/SOC = hủy rồi gửi yêu cầu mới).
  Map<String, dynamic> get _rebookPrefill => {
    for (final key in const [
      'vehicle_id',
      'arrival_time',
      'departure_time',
      'soc_now',
      'soc_target',
    ])
      if (_summary[key] != null) key: _summary[key],
  };

  Future<void> _changeRequest({
    required bool confirm,
    bool rebook = false,
  }) async {
    final id = _requestId;
    if (id == null) return;
    setState(() {
      _working = true;
      _actionError = null;
    });
    try {
      if (confirm) {
        final result = await _api.confirmRequest(id);
        if (!mounted) return;
        setState(() {
          _confirmedStatus = result['status'] as String?;
          _commitment = {
            for (final key in ['committed_kwh', 'commit_until'])
              if (result[key] != null) key: result[key],
          };
        });
      } else {
        await _api.cancelRequest(id);
      }
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(confirm ? 'Đã xác nhận lịch.' : 'Đã gửi yêu cầu hủy.'),
        ),
      );
      if (!confirm && rebook) {
        final stationId = (_summary['station_id'] as num?)?.toInt();
        context.go(
          Uri(
            path: '/booking',
            queryParameters: {if (stationId != null) 'stationId': '$stationId'},
          ).toString(),
          extra: _rebookPrefill,
        );
      } else if (!confirm) {
        context.go('/sessions');
      }
    } catch (error) {
      if (mounted) setState(() => _actionError = _errorMessage(error));
    } finally {
      if (mounted) setState(() => _working = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final id = _requestId;
    final summary = _summary;
    final slots = _slotRows;
    final status =
        _confirmedStatus ?? (_data['status'] ?? summary['status'])?.toString();
    final canConfirm = status == 'SCHEDULED';
    final canCancel =
        canConfirm || status == 'CONFIRMED' || status == 'PENDING';
    final actionDisabled = _loading || _working;
    final fromSession = _data['figures_source'] == 'SESSION';
    final released = _data['schedule_active'] == false && !fromSession;
    final algorithm = (_data['algorithm'] ?? summary['algorithm'])?.toString();
    final solverStatus = (_data['solver_status'] ?? summary['solver_status'])
        ?.toString();
    final version = _version;
    final firstStart = slots.isEmpty ? null : _slotTime(slots.first);
    final lastStart = slots.isEmpty ? null : _slotTime(slots.last);
    final firstPort = slots.isEmpty
        ? '—'
        : (slots.first['port_code'] ?? slots.first['port_id'] ?? '—')
              .toString();
    final actionBar = id == null || !canCancel
        ? null
        : GlassActionBar(
            children: [
              Expanded(
                child: AppButton(
                  label: 'Hủy & đặt lại',
                  kind: AppButtonKind.ghost,
                  radius: 999,
                  fontSize: 14,
                  onPressed: actionDisabled
                      ? null
                      : () => _confirmCancel(context),
                ),
              ),
              if (canConfirm)
                Expanded(
                  child: AppButton(
                    label: _working ? 'Đang gửi…' : 'Xác nhận lịch',
                    radius: 999,
                    fontSize: 14,
                    onPressed: actionDisabled
                        ? null
                        : () => _changeRequest(confirm: true),
                  ),
                ),
            ],
          );

    return UserScaffold(
      showSimulationTag: false,
      gap: 12,
      tab: UserTab.smart,
      actionBar: actionBar,
      navWithActions: true,
      children: [
        MobileHeader(
          title: 'Kết quả lịch sạc',
          trailing: const Pill(
            'Dữ liệu máy chủ',
            bg: AppColors.successBg,
            fg: AppColors.success,
            radius: 6,
            size: 11,
          ),
        ),
        if (_loading || _working) const LinearProgressIndicator(minHeight: 3),
        if (_error != null || _actionError != null)
          _Notice(
            text: _error ?? _actionError!,
            error: true,
            onRetry: id == null ? _loadLatest : () => _loadSchedule(id),
          ),
        if (id == null && !_loading && _error == null)
          const _Notice(
            text: 'Chưa có lịch sạc. Hãy gửi yêu cầu ở màn Đặt lịch.',
          )
        else if (!_loading && _error == null && _schedule != null) ...[
          if (_statusNotice(
                status,
                released: released,
                fromSession: fromSession,
              )
              case final notice?)
            _Notice(
              key: const ValueKey('schedule-status-notice'),
              text: notice,
            ),
          if (!released) _SummaryCard(summary: summary, actual: fromSession),
          AppCard(
            color: AppColors.sky200,
            borderColor: null,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    Pill(
                      status ?? '—',
                      bg: status == 'CONFIRMED'
                          ? AppColors.success
                          : AppColors.warning,
                      fg: Colors.white,
                    ),
                    if (solverStatus != null && !released)
                      solverStatusPill(solverStatus),
                    if (version != null) Pill.neutral('Lịch v$version'),
                    MutedText(
                      [
                            if (algorithm != null && algorithm != '—')
                              algorithm,
                            if (_data['solve_ms'] != null)
                              '${_fmtNumber(_data['solve_ms'])} ms',
                          ].join(' · ').isEmpty
                          ? 'Thông tin bộ giải chưa được trả về'
                          : [
                              if (algorithm != null && algorithm != '—')
                                algorithm,
                              if (_data['solve_ms'] != null)
                                '${_fmtNumber(_data['solve_ms'])} ms',
                            ].join(' · '),
                      size: 12,
                      color: AppColors.skyInk,
                    ),
                  ],
                ),
                if (solverStatus == 'FALLBACK') ...[
                  const Gap(8),
                  MutedText(
                    'Lịch dự phòng (${algorithm ?? 'LLF'}): hợp lệ với trần công suất nhưng chưa chứng minh tối ưu.',
                    size: 12,
                    color: AppColors.skyInk,
                  ),
                ],
                const Gap(12),
                BoldText('Yêu cầu #$id', size: 18, color: AppColors.skyInk),
                const Gap(4),
                MutedText(
                  released
                      ? 'Không còn lịch hiệu lực.'
                      : slots.isEmpty
                      ? 'Chưa có slot sạc nào được xếp cho yêu cầu này.'
                      : 'Cổng $firstPort · ${formatVietnamTime(firstStart!)}–${formatVietnamTime(lastStart!.add(const Duration(minutes: 15)))}',
                  color: AppColors.skyInk,
                ),
              ],
            ),
          ),
          if (!released)
            LayoutBuilder(
              builder: (context, constraints) {
                final width = (constraints.maxWidth - 16) / 3;
                final needed =
                    (summary['energy_needed_kwh'] as num?)?.toDouble() ?? 0.0;
                final shortfall =
                    (summary['shortfall_kwh'] as num?)?.toDouble() ?? 0.0;
                final fulfillmentPct =
                    (summary['fulfillment_pct'] as num?)?.toDouble() ??
                    (needed > 0
                        ? ((needed - shortfall) / needed * 100).clamp(
                            0.0,
                            100.0,
                          )
                        : 100.0);
                final expectedSoc =
                    (summary[fromSession ? 'soc_end' : 'expected_soc'] as num?)
                        ?.toDouble();

                final estimatedCost =
                    (summary[fromSession
                                ? 'actual_cost_vnd'
                                : 'estimated_cost_vnd']
                            as num?)
                        ?.toDouble() ??
                    slots.fold<double>(
                      0.0,
                      (sum, s) =>
                          sum +
                          ((s['slot_cost_vnd'] as num?)?.toDouble() ?? 0.0),
                    );

                return Wrap(
                  spacing: 8,
                  runSpacing: 8,
                  children: [
                    _Metric(
                      label: 'Đáp ứng nhu cầu',
                      value:
                          '${fulfillmentPct.toStringAsFixed(fulfillmentPct % 1 == 0 ? 0 : 1)}%',
                      note: expectedSoc != null
                          ? '${fromSession ? 'Pin lúc rút' : 'SOC dự kiến'}: ${expectedSoc.toStringAsFixed(expectedSoc % 1 == 0 ? 0 : 1)}%'
                          : 'theo kết quả API',
                      width: width,
                    ),
                    _Metric(
                      label: 'Điện thiếu',
                      value: shortfall.toStringAsFixed(
                        shortfall % 1 == 0 ? 0 : 2,
                      ),
                      note: 'kWh',
                      width: width,
                    ),
                    _Metric(
                      label: 'Chi phí điện',
                      value: formatVnd(estimatedCost),
                      note: fromSession ? 'thực tế (Mô phỏng)' : 'ước tính',
                      width: width,
                    ),
                  ],
                );
              },
            ),
          if (!released)
            AppCard(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Row(
                    children: [
                      Expanded(
                        child: Text(
                          fromSession
                              ? 'Slot đã sạc'
                              : 'Lịch theo slot 15 phút',
                          style: AppFonts.display(size: 17),
                        ),
                      ),
                      MutedText('${slots.length} slot', size: 12),
                    ],
                  ),
                  const Gap(10),
                  if (slots.isEmpty)
                    MutedText(
                      status == 'PENDING'
                          ? 'Yêu cầu đang chờ bộ xếp lịch.'
                          : 'Chưa có slot sạc nào được xếp cho yêu cầu này.',
                      size: 13,
                    )
                  else ...[
                    SlotScheduleChart(
                      slots: _chartSlots,
                      from: _chartStart,
                      to: _chartEnd - _chartStart < 1.0
                          ? _chartStart + 1.0
                          : _chartEnd,
                      maxKw: _maxPower,
                      tariffBands: _tariffBands,
                    ),
                    const Gap(8),
                    for (var index = 0; index < slots.length; index++)
                      _SlotLine(
                        start: _slotTime(slots[index]),
                        powerKw: _power(slots[index]),
                        port:
                            (slots[index]['port_code'] ??
                                    slots[index]['port_id'] ??
                                    '—')
                                .toString(),
                        tariffTier: slots[index]['tariff_tier']?.toString(),
                        unitPriceVnd: (slots[index]['unit_price_vnd'] as num?),
                        slotCostVnd: (slots[index]['slot_cost_vnd'] as num?),
                        last: index == slots.length - 1,
                      ),
                  ],
                ],
              ),
            ),
          if (!released && !fromSession) ?_commitmentCard(status),
          if (summary['feasibility'] is Map)
            FeasibilityCard(
              feasibility: Map<String, dynamic>.from(
                summary['feasibility'] as Map,
              ),
            ),
          if (!released &&
              !fromSession &&
              (summary['explanation'] ?? _data['explanation']) is String)
            AppCard(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const BoldText('Giải thích từ máy chủ', size: 14),
                  const Gap(6),
                  Text(
                    (summary['explanation'] ?? _data['explanation']).toString(),
                    style: AppFonts.body(size: 13, color: AppColors.body),
                  ),
                ],
              ),
            ),
        ],
      ],
    );
  }

  String? _statusNotice(
    String? status, {
    required bool released,
    required bool fromSession,
  }) {
    if (fromSession) {
      return 'Đã sạc xong: số liệu lấy từ phiên sạc thực tế (Mô phỏng), '
          'không phải lịch dự kiến.';
    }
    if (!released) return null;
    return switch (status) {
      'CANCELLED' => 'Yêu cầu đã hủy: không còn lịch hiệu lực.',
      'NO_SHOW' =>
        'Xe không check-in đúng giờ nên lịch đã được nhả: không còn lịch hiệu lực.',
      'FAILED' =>
        'Yêu cầu không được xếp lịch trước giờ rời: không còn lịch hiệu lực.',
      _ => 'Không còn lịch hiệu lực.',
    };
  }

  /// Cam kết kWh (EV-N06): có sau khi xác nhận, gợi ý xác nhận khi lịch đang SCHEDULED.
  Widget? _commitmentCard(String? status) {
    // _summary đã gộp lịch tải về và cam kết vừa trả từ POST /confirm.
    final source = _summary;
    final committed = (source['committed_kwh'] as num?)?.toDouble();
    final until = DateTime.tryParse(source['commit_until']?.toString() ?? '');
    final rounding = _data['hourly_rounding'] == true;
    if (committed == null && status != 'SCHEDULED' && !rounding) return null;
    final lines = <String>[
      if (committed != null)
        'Đã cam kết ${_fmtNumber(committed)} kWh'
            '${until == null ? '' : ' tới ${formatVietnamTime(until)}'}. '
            'Hệ thống có thể dời giờ hoặc cổng nhưng giữ đủ số kWh này; '
            'nếu cổng/trạm gặp sự cố bạn sẽ nhận thông báo khẩn.'
      else if (status == 'SCHEDULED')
        'Xác nhận lịch để được cam kết số kWh trong lịch này.',
      if (rounding)
        'Làm tròn theo giờ: khối sạc bắt đầu lúc :00, dài tròn giờ; '
            'sạc xong vui lòng rời cổng trong 15 phút.',
    ];
    return AppCard(
      color: AppColors.sky100,
      borderColor: null,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          BoldText(
            committed != null ? 'Cam kết điện năng' : 'Cam kết khi xác nhận',
            size: 14,
            color: AppColors.skyInk,
          ),
          const Gap(6),
          for (final line in lines)
            MutedText(line, size: 13, color: AppColors.skyInk),
        ],
      ),
    );
  }

  void _confirmCancel(BuildContext context) {
    showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text('Hủy yêu cầu #$_requestId?'),
        content: const Text(
          'Yêu cầu hủy sẽ được gửi tới máy chủ. Muốn đổi giờ hoặc % pin, chọn '
          '"Hủy & đặt lại" để mở form đặt lịch đã điền sẵn thông tin cũ.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(dialogContext),
            child: const Text('Giữ lịch'),
          ),
          TextButton(
            onPressed: () {
              Navigator.pop(dialogContext);
              _changeRequest(confirm: false);
            },
            style: TextButton.styleFrom(foregroundColor: AppColors.red),
            child: const Text('Chỉ hủy'),
          ),
          TextButton(
            onPressed: () {
              Navigator.pop(dialogContext);
              _changeRequest(confirm: false, rebook: true);
            },
            child: const Text('Hủy & đặt lại'),
          ),
        ],
      ),
    );
  }
}

/// Thẻ tóm tắt đầu màn (spec 13/12): pin dự kiến + giờ rời, tổng tiền điện,
/// tiết kiệm so với sạc ngay khi cắm (mốc tham chiếu) và điện đã cam kết.
/// Dòng nào thiếu trường từ máy chủ thì ẩn; không đoán số.
class _SummaryCard extends StatelessWidget {
  const _SummaryCard({required this.summary, this.actual = false});

  final Map<String, dynamic> summary;
  final bool actual;

  /// Dưới mức này coi như không tiết kiệm (tránh khoe vài trăm đồng).
  static const _smallSavingsVnd = 500;

  double? _number(String key) => (summary[key] as num?)?.toDouble();

  /// 8 → "8", 6.5 → "6,5", 8.75 → "8,75".
  static String _kwh(double value) => vnDec(
    value,
    value % 1 == 0
        ? 0
        : (value * 10) % 1 == 0
        ? 1
        : 2,
  );

  String? get _socLine {
    final soc = _number(actual ? 'soc_end' : 'expected_soc');
    final departure = DateTime.tryParse(
      summary['departure_time']?.toString() ?? '',
    );
    final socText = soc == null ? null : '${vnDec(soc, soc % 1 == 0 ? 0 : 1)}%';
    if (actual) return socText == null ? null : 'Pin lúc rút $socText';
    if (socText != null && departure != null) {
      return 'Pin dự kiến $socText lúc rời ${formatVietnamTime(departure)}';
    }
    if (socText != null) return 'Pin dự kiến $socText';
    if (departure != null) return 'Giờ rời ${formatVietnamTime(departure)}';
    return null;
  }

  String? get _savingsLine {
    final savings = _number('savings_vnd');
    final reference = _number('reference_cost_vnd');
    if (savings == null || reference == null) return null;
    if (savings < _smallSavingsVnd) {
      return 'Lịch này không rẻ hơn sạc ngay khi cắm (mốc tham chiếu, '
          '${vnInt(reference)} đ): khung giờ xe đỗ không có giá điện thấp hơn '
          'đáng kể, hoặc trần công suất buộc dời slot.';
    }
    return 'Tiết kiệm ${vnInt(savings)} đ so với sạc ngay khi cắm '
        '(mốc tham chiếu): sạc ngay tốn ${vnInt(reference)} đ.';
  }

  @override
  Widget build(BuildContext context) {
    final cost = _number(actual ? 'actual_cost_vnd' : 'estimated_cost_vnd');
    final committed = _number('committed_kwh');
    final commitUntil = DateTime.tryParse(
      summary['commit_until']?.toString() ?? '',
    );
    final lines = <(IconData, String)>[
      if (_socLine case final line?) (Icons.battery_charging_full, line),
      if (cost != null)
        (
          Icons.payments_outlined,
          '${actual ? 'Tiền điện thực tế' : 'Tổng tiền điện'} ${vnInt(cost)} đ',
        ),
      if (_savingsLine case final line?) (Icons.savings_outlined, line),
      if (committed != null)
        (
          Icons.verified_outlined,
          'Cam kết cấp ${_kwh(committed)} kWh trước '
              '${commitUntil == null ? 'giờ rời' : formatVietnamTime(commitUntil)}',
        ),
    ];
    if (lines.isEmpty) return const SizedBox.shrink();
    return AppCard(
      key: const ValueKey('schedule-summary'),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const BoldText('Tóm tắt', size: 15),
          for (final (icon, text) in lines) ...[
            const Gap(8),
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Icon(icon, size: 18, color: AppColors.blue),
                const Gap(8),
                Expanded(
                  child: Text(
                    text,
                    style: AppFonts.body(size: 13, color: AppColors.body),
                  ),
                ),
              ],
            ),
          ],
        ],
      ),
    );
  }
}

class _Notice extends StatelessWidget {
  const _Notice({
    super.key,
    required this.text,
    this.error = false,
    this.onRetry,
  });

  final String text;
  final bool error;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) => AppCard(
    color: error ? AppColors.redBg : AppColors.sky100,
    child: Row(
      children: [
        Expanded(
          child: Text(
            text,
            style: AppFonts.body(
              size: 13,
              color: error ? AppColors.red : AppColors.skyInk,
            ),
          ),
        ),
        if (onRetry != null)
          TextButton(onPressed: onRetry, child: const Text('Thử lại')),
      ],
    ),
  );
}

class _Metric extends StatelessWidget {
  const _Metric({
    required this.label,
    required this.value,
    required this.note,
    required this.width,
  });

  final String label;
  final String value;
  final String note;
  final double width;

  @override
  Widget build(BuildContext context) => SizedBox(
    width: width,
    child: AppCard(
      padding: const EdgeInsets.all(10),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          MutedText(label, size: 11, maxLines: 1),
          const Gap(3),
          FittedBox(
            fit: BoxFit.scaleDown,
            child: Text(value, style: AppFonts.numbers(size: 16)),
          ),
          MutedText(note, size: 10),
        ],
      ),
    ),
  );
}

class _SlotLine extends StatelessWidget {
  const _SlotLine({
    required this.start,
    required this.powerKw,
    required this.port,
    this.tariffTier,
    this.unitPriceVnd,
    this.slotCostVnd,
    required this.last,
  });

  final DateTime start;
  final double powerKw;
  final String port;
  final String? tariffTier;
  final num? unitPriceVnd;
  final num? slotCostVnd;
  final bool last;

  (Color, String) _tierInfo() {
    final tier = (tariffTier ?? '').toUpperCase();
    if (tier.contains('PEAK') && !tier.contains('OFF')) {
      return (AppColors.warning, 'Cao điểm');
    }
    if (tier.contains('OFF')) {
      return (AppColors.success, 'Thấp điểm');
    }
    if (tier.contains('NORMAL')) {
      return (AppColors.blue, 'Bình thường');
    }
    // Máy chủ không trả khung giá: không đoán theo giờ.
    return (AppColors.muted, 'Chưa có giá');
  }

  @override
  Widget build(BuildContext context) {
    final (dotColor, tierLabel) = _tierInfo();
    final energyKwh = powerKw * 0.25;
    final unitPrice = unitPriceVnd;
    final effectiveCost =
        slotCostVnd ?? (unitPrice == null ? null : energyKwh * unitPrice);

    return Container(
      padding: const EdgeInsets.symmetric(vertical: 8),
      decoration: BoxDecoration(
        border: last
            ? null
            : const Border(bottom: BorderSide(color: AppColors.divider)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Container(
                width: 8,
                height: 8,
                margin: const EdgeInsets.only(right: 6),
                decoration: BoxDecoration(
                  color: dotColor,
                  shape: BoxShape.circle,
                ),
              ),
              Text(
                tierLabel,
                style: AppFonts.body(
                  size: 11,
                  weight: FontWeight.w600,
                  color: dotColor,
                ),
              ),
              const Gap(6),
              Expanded(
                child: Text(
                  '${formatVietnamTime(start)} · Cổng $port · ${powerKw.toStringAsFixed(1)} kW',
                  style: AppFonts.body(size: 12),
                  overflow: TextOverflow.ellipsis,
                ),
              ),
              Text(
                effectiveCost == null ? '—' : formatVnd(effectiveCost),
                style: AppFonts.numbers(size: 13, weight: FontWeight.w600),
              ),
            ],
          ),
          const Gap(2),
          Row(
            children: [
              const Gap(14),
              MutedText(
                unitPrice == null
                    ? 'Đơn giá: —'
                    : 'Đơn giá: ${formatVnd(unitPrice)}/kWh',
                size: 11,
              ),
              const Spacer(),
              MutedText('${energyKwh.toStringAsFixed(2)} kWh', size: 11),
            ],
          ),
        ],
      ),
    );
  }
}

/// Kết quả kiểm tra khả thi khi đặt lịch (POST /ai/feasibility qua Backend).
class FeasibilityCard extends StatelessWidget {
  const FeasibilityCard({super.key, required this.feasibility});

  final Map<String, dynamic> feasibility;

  static const _kinds = {
    'SHIFT_TIME': 'Dời giờ',
    'EXTEND_DEPARTURE': 'Ở lại lâu hơn',
    'OTHER_STATION': 'Trạm khác cùng cụm',
  };

  static String _kwh(Object? value) {
    final number = (value as num?)?.toDouble() ?? 0;
    return number.toStringAsFixed(number % 1 == 0 ? 0 : 2);
  }

  @override
  Widget build(BuildContext context) {
    final status = feasibility['status']?.toString();
    final requested = feasibility['requested'] is Map
        ? Map<String, dynamic>.from(feasibility['requested'] as Map)
        : const <String, dynamic>{};
    final alternatives = (feasibility['alternatives'] as List? ?? const [])
        .whereType<Map>()
        .map(Map<String, dynamic>.from)
        .toList();
    final (label, bg, fg) = switch (status) {
      'FULL' => ('Đủ điện', AppColors.successBg, AppColors.success),
      'PARTIAL' => ('Thiếu một phần', AppColors.warningBg, AppColors.warning),
      _ => ('Không còn chỗ', AppColors.redBg, AppColors.red),
    };
    return AppCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Expanded(
                child: BoldText('Kiểm tra khả thi khi đặt', size: 14),
              ),
              Pill(label, bg: bg, fg: fg, radius: 6, size: 11),
            ],
          ),
          const Gap(6),
          MutedText(
            'Ước lượng nhanh bằng phần công suất còn dư: '
            '${_kwh(requested['expected_kwh'])}/${_kwh(feasibility['energy_needed_kwh'])} kWh. '
            'Lịch chính thức ở trên.',
            size: 12,
          ),
          if (requested['explanation'] is String) ...[
            const Gap(4),
            Text(
              requested['explanation'] as String,
              style: AppFonts.body(size: 13, color: AppColors.body),
            ),
          ],
          if (alternatives.isNotEmpty) ...[
            const Gap(10),
            const BoldText('Phương án khác', size: 13),
            const Gap(6),
            for (final option in alternatives)
              Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Pill(
                      _kinds[option['kind']] ?? option['kind'].toString(),
                      radius: 6,
                      size: 11,
                    ),
                    const Gap(8),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          BoldText(
                            '${_kwh(option['expected_kwh'])} kWh dự kiến',
                            size: 13,
                          ),
                          MutedText(
                            option['explanation']?.toString() ?? '',
                            size: 12,
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
              ),
            const MutedText(
              'Muốn đổi theo phương án: hủy yêu cầu này rồi đặt lại.',
              size: 12,
            ),
          ],
        ],
      ),
    );
  }
}
