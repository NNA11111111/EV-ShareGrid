import 'dart:async';
import 'dart:convert';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../data/idempotency.dart';
import '../../data/job_poller.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/glass.dart';

/// U5 – Form đặt lịch: chọn xe, giờ đến/lấy xe, SOC hiện tại/mục tiêu,
/// kiểm tra 4 điều kiện trước khi gửi vào hàng đợi cụm.
class BookingScreen extends StatefulWidget {
  const BookingScreen({
    super.key,
    this.stationId,
    this.prefill,
    this.client,
    this.quick = false,
  });
  final int? stationId;

  /// Mở ở luồng 1 bước "Rời lúc mấy giờ, cần bao nhiêu %": cắm sạc từ slot
  /// 15 phút kế tiếp, chỉ hỏi giờ rời và mức pin cần.
  final bool quick;

  /// Giá trị điền sẵn khi "Hủy & đặt lại" từ màn kết quả: `vehicle_id`,
  /// `arrival_time`, `departure_time` (ISO 8601), `soc_now`, `soc_target`.
  final Map<String, dynamic>? prefill;
  final ApiClient? client;
  @override
  State<BookingScreen> createState() => _BookingScreenState();
}

class _BookingScreenState extends State<BookingScreen> {
  ApiClient get _api => widget.client ?? apiClient;
  static const _eta = 0.90;
  static const _slot = Duration(minutes: 15);
  static const _horizon = Duration(hours: 24);
  List<Map<String, dynamic>> _vehicles = [];
  List<Map<String, dynamic>> _stations = [];
  Map<String, dynamic>? _vehicle;
  Map<String, dynamic>? _station;
  Map<String, dynamic>? _stationDetail;
  late DateTime _arrival;
  late DateTime _departure;
  double _socNow = 30;
  double _socTarget = 80;
  late bool _quick = widget.quick;
  // Tùy chọn "Làm tròn theo giờ" (EV-N06), mặc định tắt.
  bool _hourlyRounding = false;
  bool _loadingData = false;
  bool _loadingStation = false;
  bool _submitting = false;
  String? _loadError;
  String? _submitError;

  /// `detail.suggestions` of the last rejected booking (ticket 13):
  /// `TIME_WINDOW` refills the times, `STATION` switches station.
  List<Map<String, dynamic>> _suggestions = const [];

  /// One `idempotency_key` per form payload: resending the same booking
  /// (after a network error or a double tap) reuses it, so the server never
  /// creates a duplicate request; a changed payload gets a new key.
  String? _idempotencyKey;
  String? _keyedPayload;

  /// Set after `202 Accepted`: the form is replaced by the "Đang tối ưu" view
  /// that polls `GET /jobs/{job_id}` until the schedule exists or fails.
  int? _pendingRequestId;
  int? _pendingJobId;
  String? _jobStatus;
  String? _pollNotice;
  JobPoller? _poller;

  @override
  void initState() {
    super.initState();
    _arrival = _horizonStart().add(_slot);
    _departure = _arrival.add(const Duration(hours: 2));
    _applyPrefillTimes();
    _loadUserData();
  }

  @override
  void dispose() {
    _poller?.cancel();
    super.dispose();
  }

  /// Giữ giờ cũ nếu giờ đến chưa qua; nếu đã qua thì giữ độ dài đỗ xe cũ,
  /// bắt đầu từ slot kế tiếp.
  void _applyPrefillTimes() {
    final prefill = widget.prefill;
    final arrival = DateTime.tryParse(
      prefill?['arrival_time']?.toString() ?? '',
    );
    final departure = DateTime.tryParse(
      prefill?['departure_time']?.toString() ?? '',
    );
    if (arrival == null || departure == null || !departure.isAfter(arrival)) {
      return;
    }
    if (arrival.isBefore(_arrival)) {
      _departure = _arrival.add(departure.difference(arrival));
    } else {
      _arrival = arrival.toUtc();
      _departure = departure.toUtc();
    }
  }

  Future<void> _loadUserData() async {
    final profile = _api.currentUser;
    if (profile == null) {
      setState(
        () => _loadError = 'Đăng nhập để tải xe và trạm sạc của máy chủ.',
      );
      return;
    }
    final rawVehicles = profile['vehicles'];
    final vehicles = rawVehicles is List
        ? rawVehicles.whereType<Map>().map(Map<String, dynamic>.from).toList()
        : <Map<String, dynamic>>[];
    final prefill = widget.prefill;
    final prefillVehicle = vehicles
        .where((vehicle) => vehicle['vehicle_id'] == prefill?['vehicle_id'])
        .firstOrNull;
    setState(() {
      _vehicles = vehicles;
      _vehicle =
          prefillVehicle ??
          vehicles.cast<Map<String, dynamic>?>().firstWhere(
            (vehicle) => vehicle?['is_default'] == true,
            orElse: () => vehicles.isEmpty ? null : vehicles.first,
          );
      if (_vehicle != null) {
        _socTarget =
            (_vehicle!['default_soc_target'] as num?)?.toDouble() ?? 80;
      }
      final socNow = (prefill?['soc_now'] as num?)?.toDouble();
      final socTarget = (prefill?['soc_target'] as num?)?.toDouble();
      if (socNow != null && socTarget != null && socNow < socTarget) {
        _socNow = socNow;
        _socTarget = socTarget;
      }
      _loadingData = true;
      _loadError = null;
    });
    try {
      final stations = await _api.getActiveStations();
      if (stations.isEmpty) {
        throw const FormatException(
          'Chưa có trạm nào đang hoạt động để đặt lịch.',
        );
      }
      final selected = stations
          .where((station) => station['station_id'] == widget.stationId)
          .firstOrNull;
      if (widget.stationId != null && selected == null) {
        if (!mounted) return;
        setState(() {
          _stations = stations;
          _loadError = 'Trạm được chọn chưa hoạt động. Hãy chọn trạm khác.';
        });
        return;
      }
      final station = selected ?? stations.first;
      final detail = await _api.getStation(
        (station['station_id'] as num).toInt(),
      );
      if (!mounted) return;
      setState(() {
        _stations = stations;
        _station = station;
        _stationDetail = detail;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() => _loadError = _errorMessage(error));
    } finally {
      if (mounted) setState(() => _loadingData = false);
    }
  }

  Future<void> _selectStation(int stationId) async {
    final station = _stations.firstWhere(
      (item) => (item['station_id'] as num).toInt() == stationId,
    );
    setState(() {
      _station = station;
      _stationDetail = null;
      _loadingStation = true;
      _loadError = null;
    });
    try {
      final detail = await _api.getStation(stationId);
      if (mounted && _station?['station_id'] == stationId) {
        setState(() => _stationDetail = detail);
      }
    } catch (error) {
      if (mounted && _station?['station_id'] == stationId) {
        setState(() => _loadError = _errorMessage(error));
      }
    } finally {
      if (mounted && _station?['station_id'] == stationId) {
        setState(() => _loadingStation = false);
      }
    }
  }

  /// Luồng 1 bước: xe cắm từ slot 15 phút kế tiếp và rời sau [hours] giờ.
  void _leaveAfter(int hours) => setState(() {
    _arrival = _horizonStart().add(_slot);
    _departure = _arrival.add(Duration(hours: hours));
    _submitError = null;
  });

  void _setTarget(double target) => setState(() {
    _socTarget = target;
    if (_socNow >= target) _socNow = max(0, target - 10);
  });

  Future<void> _submit() async {
    if (_quick && _arrival.isBefore(_horizonStart())) {
      // Slot "cắm từ" đã trôi qua khi form còn mở: dời cả khung, giữ độ dài.
      final parked = _departure.difference(_arrival);
      _arrival = _horizonStart().add(_slot);
      _departure = _arrival.add(parked);
    }
    final timeError = _validateTimes();
    if (timeError != null) {
      setState(() => _submitError = timeError);
      return;
    }
    final profile = _api.currentUser;
    final vehicleId = _vehicle?['vehicle_id'];
    final stationId = _station?['station_id'];
    if (profile == null || vehicleId is! num || stationId is! num) {
      setState(
        () => _submitError =
            'Thiếu thông tin tài khoản, xe hoặc trạm từ máy chủ.',
      );
      return;
    }
    final userId = (profile['user_id'] as num).toInt();
    final arrivalTime = _arrival.toIso8601String();
    final departureTime = _departure.toIso8601String();
    final idempotencyKey = _keyFor(
      jsonEncode([
        userId,
        vehicleId,
        stationId,
        arrivalTime,
        departureTime,
        _socNow,
        _socTarget,
      ]),
    );
    setState(() {
      _submitting = true;
      _submitError = null;
      _suggestions = const [];
    });
    try {
      final result = await _api.submitBooking(
        userId: userId,
        vehicleId: vehicleId.toInt(),
        stationId: stationId.toInt(),
        arrivalTime: arrivalTime,
        departureTime: departureTime,
        socNow: _socNow,
        socTarget: _socTarget,
        hourlyRounding: _hourlyRounding,
        idempotencyKey: idempotencyKey,
      );
      if (!mounted) return;
      final requestId = (result['request_id'] as num?)?.toInt();
      final jobId = (result['job_id'] as num?)?.toInt();
      if (requestId == null || jobId == null) {
        throw const FormatException(
          'Máy chủ không trả request_id/job_id cho yêu cầu đặt lịch.',
        );
      }
      setState(() {
        _pendingRequestId = requestId;
        _pendingJobId = jobId;
        _jobStatus = result['status']?.toString();
        _pollNotice = null;
      });
      _startPolling(jobId);
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _submitError = _errorMessage(error);
        _suggestions = error is ApiException ? error.suggestions : const [];
      });
    } finally {
      if (mounted) setState(() => _submitting = false);
    }
  }

  void _applyTimeWindow(Map<String, dynamic> suggestion) {
    final arrival = DateTime.tryParse(
      suggestion['arrival_time']?.toString() ?? '',
    );
    final departure = DateTime.tryParse(
      suggestion['departure_time']?.toString() ?? '',
    );
    if (arrival == null || departure == null) return;
    setState(() {
      _arrival = arrival.toUtc();
      _departure = departure.toUtc();
      _submitError = null;
      _suggestions = const [];
    });
    final stationId = (suggestion['station_id'] as num?)?.toInt();
    if (stationId != null && stationId != _station?['station_id']) {
      _applyStation(suggestion);
    }
  }

  void _applyStation(Map<String, dynamic> suggestion) {
    final stationId = (suggestion['station_id'] as num?)?.toInt();
    if (stationId == null) return;
    setState(() {
      if (!_stations.any((row) => row['station_id'] == stationId)) {
        _stations = [
          ..._stations,
          {
            'station_id': stationId,
            'cluster_id': suggestion['cluster_id'],
            'name': suggestion['name'],
            'address': suggestion['address'],
          },
        ];
      }
      _submitError = null;
      _suggestions = const [];
    });
    _selectStation(stationId);
  }

  void _startPolling(int jobId) {
    _poller?.cancel();
    _poller = JobPoller(
      api: _api,
      jobId: jobId,
      onCompleted: (requestId) {
        if (!mounted) return;
        context.go(
          '/schedule',
          extra: {
            'request_id': requestId ?? _pendingRequestId,
            'job_id': jobId,
          },
        );
      },
      onStopped: (reason, message) {
        if (!mounted) return;
        _stopPolling(switch (reason) {
          JobStop.timedOut =>
            'Máy chủ vẫn đang xếp lịch cho yêu cầu #$_pendingRequestId. '
                'Bấm gửi lại để theo dõi tiếp (không tạo yêu cầu mới) '
                'hoặc xem ở mục Phiên sạc.',
          JobStop.failed =>
            '${message ?? 'Bộ lập lịch không xếp được lịch.'} '
                'Yêu cầu #$_pendingRequestId vẫn chờ xếp lịch.',
          JobStop.rejected => message ?? 'Không đọc được lượt tối ưu.',
        });
      },
      onProgress: (status, notice) {
        if (!mounted) return;
        setState(() {
          if (status != null) _jobStatus = status;
          _pollNotice = notice;
        });
      },
    )..start();
  }

  void _stopPolling(String message) {
    _poller?.cancel();
    setState(() {
      _pendingRequestId = null;
      _pendingJobId = null;
      _jobStatus = null;
      _pollNotice = null;
      _submitError = message;
    });
  }

  String _keyFor(String payload) {
    if (_idempotencyKey == null || _keyedPayload != payload) {
      _idempotencyKey = newIdempotencyKey('booking');
      _keyedPayload = payload;
    }
    return _idempotencyKey!;
  }

  DateTime _horizonStart() {
    final now = DateTime.now().toUtc();
    return DateTime.utc(
      now.year,
      now.month,
      now.day,
      now.hour,
      now.minute - now.minute % _slot.inMinutes,
    );
  }

  String? _validateTimes() {
    if (!_departure.isAfter(_arrival)) {
      return 'Giờ lấy xe phải sau giờ đến.';
    }
    final start = _horizonStart();
    final end = start.add(_horizon);
    if (_arrival.isBefore(start) || _departure.isAfter(end)) {
      return 'Chọn giờ trong 24 giờ xếp lịch, đến ${_dateTimeLabel(end)}.';
    }
    return null;
  }

  /// Errors in the shared contract carry a Vietnamese `message` meant for
  /// the user as-is; older string details keep the HTTP status suffix.
  String _errorMessage(Object error) => switch (error) {
    ApiException(code: _?) => error.message,
    ApiException() => error.userMessage,
    FormatException(:final message) => message,
    TimeoutException() => 'Máy chủ phản hồi quá lâu. Vui lòng thử lại.',
    _ => 'Không thể kết nối máy chủ. Vui lòng thử lại.',
  };

  String get _connector => _vehicle?['connector_type']?.toString() ?? '';
  String? get _vehicleTypeLabel => switch (_vehicle?['vehicle_type']) {
    'CAR' => 'Ô tô',
    'MOTORBIKE' => 'Xe máy',
    _ => null,
  };
  double get _batteryKwh => (_vehicle?['battery_kwh'] as num?)?.toDouble() ?? 0;
  double get _maxKw => (_vehicle?['max_kw'] as num?)?.toDouble() ?? 0;

  String _dateTimeLabel(DateTime instant) =>
      '${formatChargingDate(vietnamWallTime(instant))} · ${formatVietnamTime(instant)}';

  double get _energy => (_socTarget - _socNow) / 100 * _batteryKwh / _eta;

  List<Map<String, dynamic>> get _compatible {
    final ports = _stationDetail?['ports'];
    if (ports is! List) return [];
    return ports
        .whereType<Map>()
        .map(Map<String, dynamic>.from)
        .where(
          (port) =>
              port['connector_type'] == _connector &&
              port['status'] == 'ACTIVE',
        )
        .toList();
  }

  Future<void> _pick(bool arrival) async {
    final localTime = vietnamWallTime(arrival ? _arrival : _departure);
    final today = vietnamWallTime(DateTime.now());
    final tomorrow = today.add(const Duration(days: 1));
    final day = await showDialog<DateTime>(
      context: context,
      builder: (dialogContext) => SimpleDialog(
        title: Text(arrival ? 'Chọn ngày đến' : 'Chọn ngày lấy xe'),
        children: [
          for (final (label, date) in [
            ('Hôm nay', today),
            ('Ngày mai', tomorrow),
          ])
            SimpleDialogOption(
              onPressed: () => Navigator.pop(dialogContext, date),
              child: Text('$label · ${formatChargingDate(date)}'),
            ),
        ],
      ),
    );
    if (!mounted || day == null) return;
    final time = await showTimePicker(
      context: context,
      initialTime: TimeOfDay.fromDateTime(localTime),
      helpText: arrival ? 'Chọn giờ đến' : 'Chọn giờ lấy xe',
      cancelText: 'Hủy',
      confirmText: 'Chọn',
      hourLabelText: 'Giờ',
      minuteLabelText: 'Phút',
      builder: (context, child) => MediaQuery(
        data: MediaQuery.of(context).copyWith(alwaysUse24HourFormat: true),
        child: child!,
      ),
    );
    if (!mounted || time == null) return;
    final instant = DateTime.utc(
      day.year,
      day.month,
      day.day,
      time.hour,
      time.minute,
    ).subtract(vietnamOffset);
    setState(() {
      if (arrival) {
        _arrival = instant;
      } else {
        _departure = instant;
      }
      _submitError = null;
    });
  }

  static const _leaveHours = [1, 2, 4, 8];
  static const _targets = [50, 80, 90, 100];

  /// Luồng 1 bước: "Rời lúc mấy giờ, cần bao nhiêu %". Pin lúc cắm và số kWh
  /// là ước tính (chưa đọc được pin từ xe), có nhãn trên màn.
  Widget _quickSection({required String? timeError, required bool socOk}) {
    final parked = _departure.difference(_arrival);
    return _Section(
      label: '2. Rời lúc mấy giờ, cần bao nhiêu %?',
      children: [
        MutedText(
          'Cắm sạc từ ${_dateTimeLabel(_arrival)} (slot 15 phút kế tiếp).',
          size: 12,
        ),
        BoldText('Rời lúc', size: 13),
        Wrap(
          spacing: 6,
          runSpacing: 6,
          children: [
            for (final hours in _leaveHours)
              ChoiceChip(
                key: ValueKey('quick-leave-$hours'),
                label: Text(
                  '${formatVietnamTime(_horizonStart().add(_slot).add(Duration(hours: hours)))} (+$hours giờ)',
                ),
                selected: parked == Duration(hours: hours),
                onSelected: (_) => _leaveAfter(hours),
              ),
            ActionChip(
              key: const ValueKey('quick-leave-other'),
              avatar: const Icon(AppIcons.clock, size: 16),
              label: const Text('Giờ khác'),
              onPressed: () => _pick(false),
            ),
          ],
        ),
        MutedText('Giờ rời: ${_dateTimeLabel(_departure)}', size: 12),
        if (timeError != null)
          MutedText(timeError, color: AppColors.red, size: 12),
        BoldText('Cần sạc tới', size: 13),
        Wrap(
          spacing: 6,
          runSpacing: 6,
          children: [
            for (final target in _targets)
              ChoiceChip(
                key: ValueKey('quick-target-$target'),
                label: Text('$target%'),
                selected: _socTarget.round() == target,
                onSelected: (_) => _setTarget(target.toDouble()),
              ),
          ],
        ),
        _SocSlider(
          label: 'Pin lúc cắm (ước tính)',
          value: _socNow,
          onChanged: (v) => setState(() => _socNow = v),
        ),
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
          decoration: BoxDecoration(
            color: AppColors.sky100,
            borderRadius: BorderRadius.circular(12),
          ),
          child: Text(
            socOk
                ? 'Cần khoảng ${vnDec(_energy, 1)} kWh (ước tính từ '
                      '${_socNow.round()}% → ${_socTarget.round()}%, pin '
                      '${vnDec(_batteryKwh, 1)} kWh). Máy chủ xếp lịch dưới trần '
                      'trạm/cụm và báo nếu thiếu.'
                : 'Mức cần sạc phải lớn hơn pin lúc cắm.',
            style: AppFonts.body(
              size: 13,
              color: socOk ? AppColors.ink : AppColors.red,
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildOptimizing() {
    final status = switch (_jobStatus) {
      'RUNNING' =>
        'Bộ lập lịch đang xếp cổng, khung 15 phút và công suất cho toàn cụm.',
      'FAILED' => 'Lượt tối ưu vừa lỗi, máy chủ sẽ tự thử lại.',
      _ => 'Yêu cầu đã vào hàng đợi của cụm, chờ bộ lập lịch.',
    };
    return UserScaffold(
      showSimulationTag: false,
      gap: 14,
      actionBar: GlassActionBar(
        children: [
          Expanded(
            child: AppButton(
              label: 'Đang tối ưu…',
              icon: AppIcons.ai,
              radius: 999,
              height: 54,
              kind: AppButtonKind.outline,
            ),
          ),
        ],
      ),
      children: [
        const MobileHeader(title: 'Đặt lịch sạc'),
        AppCard(
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Row(
                children: [
                  const IconBox(AppIcons.ai, size: 48),
                  const Gap(12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const BoldText('Đang tối ưu lịch'),
                        MutedText(
                          'Yêu cầu #$_pendingRequestId · lượt tối ưu #$_pendingJobId',
                          size: 12,
                        ),
                      ],
                    ),
                  ),
                ],
              ),
              const Gap(14),
              const LinearProgressIndicator(minHeight: 3),
              const Gap(12),
              Text(status, style: AppFonts.body(size: 13)),
              if (_pollNotice != null) ...[
                const Gap(8),
                MutedText(_pollNotice!, size: 12, color: AppColors.red),
              ],
              const Gap(8),
              MutedText(
                'Lịch được xếp chung với các yêu cầu đang hoạt động trong cụm; '
                'màn kết quả mở khi máy chủ có lịch.',
                size: 12,
              ),
            ],
          ),
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    if (_pendingJobId != null) return _buildOptimizing();
    final userIsSignedIn = _api.currentUser != null;
    final connectorOk = _compatible.isNotEmpty;
    final socOk = _vehicle != null && _socNow < _socTarget && _socTarget <= 100;
    final timeError = _validateTimes();
    final timeOk = timeError == null;
    final allOk = connectorOk && socOk && timeOk && _station != null;
    final codes = _compatible.map((port) => port['port_code']).join(', ');
    final vehicleName = [
      _vehicle?['brand'],
      _vehicle?['model_name'],
    ].where((part) => part != null && part.toString().isNotEmpty).join(' ');
    final stationPower = (_station?['station_power_kw'] as num?)?.toDouble();
    final stationHours = _stationDetail?['is_24h'] == true
        ? 'mở 24/7'
        : '${_stationDetail?['open_time'] ?? '—'}–${_stationDetail?['close_time'] ?? '—'}';
    final buttonLabel = _submitting
        ? 'Đang gửi và xếp lịch…'
        : userIsSignedIn
        ? 'Gửi yêu cầu & Xếp lịch'
        : 'Đăng nhập để gửi yêu cầu';

    return UserScaffold(
      showSimulationTag: false,
      gap: 14,
      actionBar: GlassActionBar(
        children: [
          Expanded(
            child: AppButton(
              label: buttonLabel,
              icon: AppIcons.ai,
              radius: 999,
              height: 54,
              kind: allOk ? AppButtonKind.primary : AppButtonKind.outline,
              onPressed: _submitting
                  ? null
                  : !userIsSignedIn
                  ? () => context.go(
                      Uri(
                        path: '/login',
                        queryParameters: {
                          'next': GoRouterState.of(context).uri.toString(),
                        },
                      ).toString(),
                    )
                  : allOk
                  ? _submit
                  : null,
            ),
          ),
        ],
      ),
      children: [
        MobileHeader(
          title: 'Đặt lịch sạc',
          onBack: () => context.go(
            widget.stationId == null ? '/home' : '/station/${widget.stationId}',
          ),
        ),
        if (_loadingData || _loadingStation || _submitting)
          const LinearProgressIndicator(minHeight: 3),
        if (_loadError != null) _ErrorBox(_loadError!),
        SegmentedButton<bool>(
          segments: const [
            ButtonSegment(value: true, label: Text('Nhanh 1 bước')),
            ButtonSegment(value: false, label: Text('Chi tiết')),
          ],
          selected: {_quick},
          showSelectedIcon: false,
          onSelectionChanged: (selection) => setState(() {
            _quick = selection.first;
            if (_quick && _arrival.isBefore(_horizonStart().add(_slot))) {
              final parked = _departure.difference(_arrival);
              _arrival = _horizonStart().add(_slot);
              _departure = _arrival.add(parked);
            }
          }),
        ),
        AppCard(
          padding: const EdgeInsets.all(12),
          child: Row(
            children: [
              const IconBox(AppIcons.station, size: 48),
              const Gap(12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    BoldText(_station?['name']?.toString() ?? 'Chưa chọn trạm'),
                    MutedText(
                      _station == null
                          ? 'Đang tải danh sách trạm thật từ máy chủ.'
                          : 'Cụm ${_station?['cluster_id']} · $stationHours · trần trạm ${stationPower == null ? '—' : vnDec(stationPower, 1)} kW',
                      size: 12,
                    ),
                  ],
                ),
              ),
              if (_stations.isNotEmpty &&
                  (_stations.length > 1 || _station == null))
                SizedBox(
                  width: 110,
                  child: DropdownButtonFormField<int>(
                    initialValue: (_station?['station_id'] as num?)?.toInt(),
                    isExpanded: true,
                    isDense: true,
                    decoration: const InputDecoration(labelText: 'Đổi trạm'),
                    items: [
                      for (final station in _stations)
                        DropdownMenuItem(
                          value: (station['station_id'] as num).toInt(),
                          child: Text('#${station['station_id']}'),
                        ),
                    ],
                    onChanged: (id) {
                      if (id != null) _selectStation(id);
                    },
                  ),
                ),
            ],
          ),
        ),
        _Section(
          label: '1. Chọn xe',
          children: [
            if (_vehicles.isEmpty) ...[
              const MutedText(
                'Bạn chưa đăng ký xe nào. Thêm xe để đặt lịch sạc.',
                size: 13,
              ),
              const Gap(8),
              AppButton(
                label: 'Thêm xe',
                kind: AppButtonKind.soft,
                height: 44,
                onPressed: () => context.go('/garage'),
              ),
            ] else
              DropdownButtonFormField<int>(
                initialValue: (_vehicle?['vehicle_id'] as num?)?.toInt(),
                isExpanded: true,
                style: AppFonts.body(size: 14, weight: FontWeight.w600),
                items: [
                  for (final vehicle in _vehicles)
                    DropdownMenuItem(
                      value: (vehicle['vehicle_id'] as num).toInt(),
                      child: Text(
                        '${vehicle['nickname'] ?? vehicle['model_name']} · ${vehicle['plate_number']}${vehicle['is_default'] == true ? ' (mặc định)' : ''}',
                        overflow: TextOverflow.ellipsis,
                      ),
                    ),
                ],
                onChanged: (id) => setState(() {
                  _vehicle = _vehicles.firstWhere(
                    (vehicle) => (vehicle['vehicle_id'] as num).toInt() == id,
                  );
                  _socTarget =
                      (_vehicle!['default_soc_target'] as num?)?.toDouble() ??
                      80;
                  if (_socNow >= _socTarget) _socNow = _socTarget - 10;
                }),
              ),
            Wrap(
              spacing: 6,
              runSpacing: 6,
              children: [
                if (_vehicle != null) ...[
                  if (_vehicleTypeLabel case final type?) Pill.sky(type),
                  Pill.neutral(vehicleName),
                  Pill.neutral(_connector),
                  Pill.neutral('Pin ${vnDec(_batteryKwh, 1)} kWh'),
                  Pill.neutral('Tối đa ${vnDec(_maxKw, 1)} kW'),
                ],
              ],
            ),
            Wrap(
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                MutedText(
                  'Xe và thông số được tải từ tài khoản máy chủ. ',
                  size: 12,
                ),
                LinkText(
                  'Quản lý xe',
                  size: 12,
                  onTap: () => context.go('/garage'),
                ),
              ],
            ),
          ],
        ),
        if (_quick) _quickSection(timeError: timeError, socOk: socOk),
        if (!_quick)
          _Section(
            label: '2. Thời gian xe ở trạm',
            children: [
              Row(
                children: [
                  Expanded(
                    child: _TimeTile(
                      label: 'Giờ đến (arrival)',
                      value: _dateTimeLabel(_arrival),
                      onTap: () => _pick(true),
                    ),
                  ),
                  const Gap(8),
                  Expanded(
                    child: _TimeTile(
                      label: 'Giờ lấy xe (departure)',
                      value: _dateTimeLabel(_departure),
                      onTap: () => _pick(false),
                      error: !timeOk,
                    ),
                  ),
                ],
              ),
              if (timeError != null)
                MutedText(timeError, color: AppColors.red, size: 12),
              SwitchListTile(
                key: const Key('hourly-rounding'),
                contentPadding: EdgeInsets.zero,
                value: _hourlyRounding,
                onChanged: (value) => setState(() => _hourlyRounding = value),
                title: const BoldText('Làm tròn theo giờ', size: 14),
                subtitle: const MutedText(
                  'Khối sạc bắt đầu lúc :00 và dài tròn giờ. Sạc xong vui lòng '
                  'rời cổng trong 15 phút.',
                  size: 12,
                ),
              ),
            ],
          ),
        if (!_quick)
          _Section(
            label: '3. Mức pin',
            children: [
              _SocSlider(
                label: 'Pin hiện tại',
                value: _socNow,
                onChanged: (v) => setState(() => _socNow = v),
              ),
              _SocSlider(
                label: 'Pin mục tiêu',
                value: _socTarget,
                onChanged: (v) => setState(() => _socTarget = v),
              ),
              Container(
                padding: const EdgeInsets.symmetric(
                  horizontal: 12,
                  vertical: 10,
                ),
                decoration: BoxDecoration(
                  color: AppColors.bg,
                  borderRadius: BorderRadius.circular(12),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    MutedText('Năng lượng cần nạp', size: 12),
                    Text(
                      socOk
                          ? 'Ước tính (${_socTarget.round()} − ${_socNow.round()})% × ${vnDec(_batteryKwh, 1)} kWh ÷ ${vnDec(_eta, 2)} = ${vnDec(_energy, 2)} kWh'
                          : 'Pin mục tiêu phải lớn hơn pin hiện tại',
                      style: AppFonts.numbers(
                        size: 16,
                        color: socOk ? AppColors.ink : AppColors.red,
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
        _Section(
          label: 'Kiểm tra trước khi gửi',
          children: [
            _Check(
              ok: connectorOk,
              title: 'Đầu nối khớp',
              body: connectorOk
                  ? 'Xe $_connector – trạm có ${_compatible.length} cổng $_connector đang hoạt động ($codes). Máy chủ sẽ xếp cổng.'
                  : 'Máy chủ chưa xác nhận cổng $_connector đang hoạt động tại trạm này.',
            ),
            _Check(
              ok: socOk && timeOk,
              title: 'SOC & giờ hợp lệ',
              body: socOk && timeOk
                  ? '${_socNow.round()}% < ${_socTarget.round()}% ≤ 100%, giờ lấy xe sau giờ đến.'
                  : 'cần pin hiện tại < pin mục tiêu ≤ 100% và giờ lấy xe sau giờ đến.',
            ),
            _Check(
              ok: allOk,
              title: 'Đưa vào hàng đợi',
              body: allOk
                  ? 'Yêu cầu sẽ được gửi tới máy chủ để xếp cùng các yêu cầu đang hoạt động.'
                  : 'Đăng nhập, chọn xe/trạm hợp lệ và sửa các mục chưa đạt.',
            ),
            MutedText(
              'Lịch trùng của xe, giờ mở cửa và độ dài phiên do máy chủ kiểm khi nhận yêu cầu.',
              size: 12,
            ),
          ],
        ),
        if (_submitError != null) _ErrorBox(_submitError!),
        if (_suggestions.isNotEmpty)
          _Suggestions(
            suggestions: _suggestions,
            onTimeWindow: _applyTimeWindow,
            onStation: _applyStation,
          ),
      ],
    );
  }
}

class _Suggestions extends StatelessWidget {
  const _Suggestions({
    required this.suggestions,
    required this.onTimeWindow,
    required this.onStation,
  });
  final List<Map<String, dynamic>> suggestions;
  final ValueChanged<Map<String, dynamic>> onTimeWindow;
  final ValueChanged<Map<String, dynamic>> onStation;

  String _window(Map<String, dynamic> suggestion) {
    final arrival = DateTime.tryParse(
      suggestion['arrival_time']?.toString() ?? '',
    );
    final departure = DateTime.tryParse(
      suggestion['departure_time']?.toString() ?? '',
    );
    if (arrival == null || departure == null) return '';
    return '${formatChargingDate(vietnamWallTime(arrival))} '
        '${formatVietnamTime(arrival)}–${formatVietnamTime(departure)}';
  }

  String _station(Map<String, dynamic> suggestion) {
    final distance = (suggestion['distance_km'] as num?)?.toDouble();
    final ports = (suggestion['compatible_ports'] as num?)?.toInt();
    return [
      suggestion['name']?.toString() ?? 'Trạm #${suggestion['station_id']}',
      if (distance != null) '${vnDec(distance, 1)} km',
      if (ports != null) '$ports cổng ${suggestion['connector_type'] ?? ''}',
    ].join(' · ').trim();
  }

  @override
  Widget build(BuildContext context) {
    final windows = suggestions.where((s) => s['type'] == 'TIME_WINDOW');
    final stations = suggestions.where((s) => s['type'] == 'STATION');
    return AppCard(
      padding: const EdgeInsets.all(14),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const BoldText('Gợi ý từ máy chủ', size: 14),
          for (final window in windows) ...[
            const Gap(10),
            AppButton(
              label: 'Dùng khung giờ ${_window(window)}',
              icon: AppIcons.clock,
              kind: AppButtonKind.outline,
              height: 44,
              radius: 999,
              fontSize: 13,
              onPressed: () => onTimeWindow(window),
            ),
          ],
          if (stations.isNotEmpty) ...[
            const Gap(10),
            MutedText('Trạm khác phù hợp (giữ nguyên giờ):', size: 12),
            const Gap(6),
            Wrap(
              spacing: 6,
              runSpacing: 6,
              children: [
                for (final station in stations)
                  ActionChip(
                    avatar: const Icon(AppIcons.station, size: 16),
                    label: Text(_station(station)),
                    onPressed: () => onStation(station),
                  ),
              ],
            ),
          ],
        ],
      ),
    );
  }
}

class _ErrorBox extends StatelessWidget {
  const _ErrorBox(this.message);
  final String message;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.all(12),
    decoration: BoxDecoration(
      color: AppColors.redBg,
      borderRadius: BorderRadius.circular(12),
    ),
    child: Text(message, style: AppFonts.body(size: 13, color: AppColors.red)),
  );
}

class _Section extends StatelessWidget {
  const _Section({required this.label, required this.children});
  final String label;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => AppCard(
    padding: const EdgeInsets.all(14),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        BoldText(label, size: 14),
        for (final c in children) ...[const Gap(12), c],
      ],
    ),
  );
}

class _TimeTile extends StatelessWidget {
  const _TimeTile({
    required this.label,
    required this.value,
    required this.onTap,
    this.error = false,
  });
  final String label;
  final String value;
  final VoidCallback onTap;
  final bool error;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      MutedText(label, size: 12, weight: FontWeight.w600, maxLines: 1),
      const Gap(6),
      Material(
        color: Colors.white,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(12),
          side: BorderSide(color: error ? AppColors.red : AppColors.border),
        ),
        child: InkWell(
          borderRadius: BorderRadius.circular(12),
          onTap: onTap,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 12),
            child: Row(
              children: [
                const Icon(AppIcons.clock, size: 17, color: AppColors.blue),
                const Gap(6),
                Expanded(
                  child: Text(
                    value,
                    overflow: TextOverflow.ellipsis,
                    style: AppFonts.body(size: 14, weight: FontWeight.w700),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    ],
  );
}

class _SocSlider extends StatelessWidget {
  const _SocSlider({
    required this.label,
    required this.value,
    required this.onChanged,
  });
  final String label;
  final double value;
  final ValueChanged<double> onChanged;

  @override
  Widget build(BuildContext context) => Column(
    children: [
      Row(
        children: [
          Expanded(child: BoldText(label, size: 13)),
          Text(
            '${value.round()}%',
            style: AppFonts.body(
              size: 13,
              weight: FontWeight.w700,
              color: AppColors.blue,
            ),
          ),
        ],
      ),
      Slider(
        value: value,
        max: 100,
        divisions: 20,
        label: '${value.round()}%',
        onChanged: onChanged,
      ),
    ],
  );
}

class _Check extends StatelessWidget {
  const _Check({required this.ok, required this.title, required this.body});
  final bool ok;
  final String title;
  final String body;

  @override
  Widget build(BuildContext context) => Row(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Container(
        width: 22,
        height: 22,
        alignment: Alignment.center,
        decoration: BoxDecoration(
          color: ok ? AppColors.successBg : AppColors.redBg,
          shape: BoxShape.circle,
        ),
        child: Icon(
          ok ? Icons.check_rounded : Icons.close_rounded,
          size: 14,
          color: ok ? AppColors.success : AppColors.red,
        ),
      ),
      const Gap(10),
      Expanded(
        child: Text.rich(
          TextSpan(
            style: AppFonts.body(size: 13, color: AppColors.body, height: 1.45),
            children: [
              TextSpan(
                text: '$title: ',
                style: AppFonts.body(
                  size: 13,
                  weight: FontWeight.w700,
                  color: AppColors.ink,
                ),
              ),
              TextSpan(text: body),
            ],
          ),
        ),
      ),
    ],
  );
}
