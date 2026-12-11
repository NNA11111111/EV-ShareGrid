import 'dart:async';
import 'dart:convert';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../data/job_poller.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/glass.dart';

/// Sạc không đặt trước (walk-in): người dùng đang ở trạm nhập mã trạm (in
/// trên trạm / mã QR mở `/walk-in?stationId=`), chọn giờ rời và % pin; máy
/// chủ đặt giờ đến = bây giờ và xếp vào hàng chờ ảo của trạm. Màn theo dõi
/// vị trí, ETA ước tính, cổng được giữ; lịch đi đúng đường 202 + `job_id`.
class WalkInScreen extends StatefulWidget {
  const WalkInScreen({super.key, this.stationId, this.client});

  final int? stationId;
  final ApiClient? client;

  @override
  State<WalkInScreen> createState() => _WalkInScreenState();
}

class _WalkInScreenState extends State<WalkInScreen> {
  static const _queuePoll = Duration(seconds: 15);

  ApiClient get _api => widget.client ?? apiClient;
  late final _stationCode = TextEditingController(
    text: widget.stationId?.toString() ?? '',
  );
  List<Map<String, dynamic>> _vehicles = const [];
  Map<String, dynamic>? _vehicle;
  int _hours = 2;
  late DateTime _departure = _departureIn(_hours);
  double _socNow = 30;
  double _socTarget = 80;
  bool _submitting = false;
  String? _error;

  String? _idempotencyKey;
  String? _keyedPayload;

  int? _requestId;
  int? _jobId;
  Map<String, dynamic>? _walkIn;
  bool _scheduleReady = false;
  String? _notice;
  JobPoller? _poller;
  Timer? _queueTimer;

  @override
  void initState() {
    super.initState();
    final raw = _api.currentUser?['vehicles'];
    _vehicles = raw is List
        ? raw.whereType<Map>().map(Map<String, dynamic>.from).toList()
        : const [];
    _vehicle =
        _vehicles.where((v) => v['is_default'] == true).firstOrNull ??
        _vehicles.firstOrNull;
    _socTarget =
        (_vehicle?['default_soc_target'] as num?)?.toDouble() ?? _socTarget;
  }

  @override
  void dispose() {
    _poller?.cancel();
    _queueTimer?.cancel();
    _stationCode.dispose();
    super.dispose();
  }

  static DateTime _departureIn(int hours) =>
      DateTime.now().add(Duration(hours: hours));

  String _keyFor(String payload) {
    if (_idempotencyKey == null || _keyedPayload != payload) {
      final random = Random.secure();
      _idempotencyKey =
          'walkin-${List.generate(4, (_) => random.nextInt(1 << 32).toRadixString(16).padLeft(8, '0')).join()}';
      _keyedPayload = payload;
    }
    return _idempotencyKey!;
  }

  static String _message(Object error) => switch (error) {
    ApiException(code: _?) => error.message,
    ApiException() => error.userMessage,
    _ => 'Không thể kết nối máy chủ: $error',
  };

  Future<void> _submit() async {
    final stationId = int.tryParse(_stationCode.text.trim());
    final userId = (_api.currentUser?['user_id'] as num?)?.toInt();
    final vehicleId = (_vehicle?['vehicle_id'] as num?)?.toInt();
    if (stationId == null) {
      setState(() => _error = 'Nhập mã trạm là số in trên trạm hoặc mã QR.');
      return;
    }
    if (userId == null || vehicleId == null) {
      setState(() => _error = 'Cần đăng nhập và có ít nhất một xe.');
      return;
    }
    // The departure was picked a while ago: keep the same parked time.
    if (_departure.isBefore(DateTime.now().add(const Duration(minutes: 15)))) {
      _departure = _departureIn(_hours);
    }
    final departure = formatVietnamIso(_departure);
    final key = _keyFor(
      jsonEncode([
        userId,
        vehicleId,
        stationId,
        departure,
        _socNow,
        _socTarget,
      ]),
    );
    setState(() {
      _submitting = true;
      _error = null;
    });
    try {
      final result = await _api.submitWalkIn(
        userId: userId,
        vehicleId: vehicleId,
        stationId: stationId,
        departureTime: departure,
        socNow: _socNow,
        socTarget: _socTarget,
        idempotencyKey: key,
      );
      final requestId = (result['request_id'] as num?)?.toInt();
      final jobId = (result['job_id'] as num?)?.toInt();
      if (requestId == null || jobId == null) {
        throw const FormatException(
          'Máy chủ không trả request_id/job_id cho yêu cầu sạc.',
        );
      }
      if (!mounted) return;
      setState(() {
        _requestId = requestId;
        _jobId = jobId;
        _walkIn = _asMap(result['walk_in']);
        _scheduleReady = false;
        _notice = null;
      });
      _follow(requestId, jobId);
    } catch (error) {
      if (mounted) setState(() => _error = _message(error));
    } finally {
      if (mounted) setState(() => _submitting = false);
    }
  }

  static Map<String, dynamic>? _asMap(Object? value) =>
      value is Map ? Map<String, dynamic>.from(value) : null;

  /// Job polling (same [JobPoller] as booking) plus the queue state every
  /// [_queuePoll].
  void _follow(int requestId, int jobId) {
    _poller?.cancel();
    _poller = JobPoller(
      api: _api,
      jobId: jobId,
      onCompleted: (_) {
        if (mounted) setState(() => _scheduleReady = true);
      },
      onStopped: (reason, message) {
        if (!mounted || reason == JobStop.timedOut) return;
        setState(() => _notice = message ?? 'Bộ lập lịch chưa xếp được lịch.');
      },
      onProgress: (_, notice) {
        if (mounted) setState(() => _notice = notice);
      },
    )..start();
    _queueTimer?.cancel();
    _queueTimer = Timer.periodic(_queuePoll, (_) => _refreshQueue(requestId));
  }

  Future<void> _refreshQueue(int requestId) async {
    try {
      final result = await _api.getWalkIn(requestId);
      if (!mounted || _requestId != requestId) return;
      final walkIn = _asMap(result['walk_in']);
      setState(() => _walkIn = walkIn);
      if (walkIn?['state'] == 'EXPIRED') _queueTimer?.cancel();
    } catch (error) {
      if (mounted) setState(() => _notice = _message(error));
    }
  }

  Future<void> _act(Future<Map<String, dynamic>> Function(int) action) async {
    final requestId = _requestId;
    if (requestId == null) return;
    setState(() => _error = null);
    try {
      await action(requestId);
      await _refreshQueue(requestId);
    } catch (error) {
      if (mounted) setState(() => _error = _message(error));
    }
  }

  @override
  Widget build(BuildContext context) => UserScaffold(
    tab: UserTab.map,
    showSimulationTag: false,
    actionBar: _requestId == null
        ? GlassActionBar(
            children: [
              Expanded(
                child: AppButton(
                  label: _submitting ? 'Đang gửi…' : 'Vào hàng chờ',
                  radius: 999,
                  onPressed: _submitting || _vehicles.isEmpty ? null : _submit,
                ),
              ),
            ],
          )
        : null,
    children: [
      MobileHeader(
        title: 'Sạc không đặt trước',
        onBack: () => context.go('/map'),
      ),
      if (_error != null) MutedText(_error!, color: AppColors.red),
      if (_requestId == null) ..._form() else ..._queue(),
    ],
  );

  List<Widget> _form() => [
    const MutedText(
      'Đang ở trạm? Nhập mã trạm in trên trụ sạc (hoặc mở bằng mã QR). '
      'Giờ đến tính từ bây giờ; bạn vào hàng chờ của trạm.',
    ),
    TextFormField(
      controller: _stationCode,
      keyboardType: TextInputType.number,
      decoration: const InputDecoration(labelText: 'Mã trạm (in trên trạm/QR)'),
    ),
    if (_vehicles.isEmpty)
      const MutedText('Tài khoản chưa có xe. Thêm xe ở Garage trước khi sạc.')
    else
      DropdownButtonFormField<int>(
        initialValue: (_vehicle?['vehicle_id'] as num?)?.toInt(),
        isExpanded: true,
        decoration: const InputDecoration(labelText: 'Xe'),
        items: [
          for (final vehicle in _vehicles)
            DropdownMenuItem(
              value: (vehicle['vehicle_id'] as num).toInt(),
              child: Text(
                '${vehicle['nickname'] ?? vehicle['model_name']} · '
                '${vehicle['plate_number'] ?? ''}',
                overflow: TextOverflow.ellipsis,
              ),
            ),
        ],
        onChanged: (id) => setState(
          () => _vehicle = _vehicles.firstWhere((v) => v['vehicle_id'] == id),
        ),
      ),
    const BoldText('Rời trạm sau'),
    Wrap(
      spacing: 8,
      children: [
        for (final hours in const [1, 2, 3, 4])
          ChoiceChip(
            label: Text('$hours giờ'),
            selected: _hours == hours,
            onSelected: (_) => setState(() {
              _hours = hours;
              _departure = _departureIn(hours);
            }),
          ),
      ],
    ),
    MutedText('Rời lúc khoảng ${formatVietnamTime(_departure)}'),
    BoldText('Pin hiện tại ${_socNow.round()}%'),
    Slider(
      value: _socNow,
      max: 95,
      divisions: 19,
      onChanged: (value) => setState(() {
        _socNow = value;
        if (_socTarget <= value) _socTarget = min(100, value + 5);
      }),
    ),
    BoldText('Pin cần đạt ${_socTarget.round()}%'),
    Slider(
      value: _socTarget,
      min: 5,
      max: 100,
      divisions: 19,
      onChanged: (value) => setState(() {
        _socTarget = value;
        if (_socNow >= value) _socNow = max(0, value - 5);
      }),
    ),
  ];

  List<Widget> _queue() {
    final walkIn = _walkIn ?? const <String, dynamic>{};
    final state = walkIn['state'];
    final eta = DateTime.tryParse('${walkIn['eta']}');
    final holdUntil = DateTime.tryParse('${walkIn['hold_expires_at']}');
    final port = walkIn['port_code'] ?? '#${walkIn['held_port_id']}';
    return [
      AppCard(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            MutedText('Yêu cầu #$_requestId · trạm #${walkIn['station_id']}'),
            const Gap(8),
            ...switch (state) {
              'WAITING' => [
                BoldText(
                  'Vị trí ${walkIn['position'] ?? '?'} / '
                  '${walkIn['queue_length'] ?? '?'}',
                ),
                MutedText(
                  eta == null
                      ? 'Chưa ước tính được giờ tới lượt trước giờ rời.'
                      : 'Tới lượt khoảng ${formatVietnamTime(eta)} (ước tính)',
                ),
                const MutedText(
                  'Giờ tới lượt là ước tính từ lịch đã xếp, không phải cam kết.',
                  size: 12,
                ),
              ],
              'HELD' => [
                BoldText(
                  'Đã giữ cổng $port cho bạn tới '
                  '${holdUntil == null ? '?' : formatVietnamTime(holdUntil)}',
                ),
                MutedText(
                  'Check-in trong ${walkIn['hold_minutes'] ?? 15} phút; quá '
                  'hạn cổng chuyển cho người kế tiếp.',
                ),
              ],
              'SEATED' => [BoldText('Đã nhận cổng $port')],
              'EXPIRED' => [
                const BoldText('Đã hết giờ giữ cổng'),
                const MutedText(
                  'Yêu cầu được đóng (không đến). Có thể vào hàng chờ lại.',
                ),
              ],
              _ => [MutedText('Trạng thái hàng chờ: ${state ?? 'chưa rõ'}')],
            },
          ],
        ),
      ),
      if (_notice != null) MutedText(_notice!, size: 12, color: AppColors.red),
      if (_scheduleReady)
        AppButton(
          label: 'Xem lịch sạc',
          onPressed: () => context.go(
            '/schedule',
            extra: {'request_id': _requestId, 'job_id': _jobId},
          ),
        )
      else
        const MutedText('Đang xếp lịch cho cụm…', size: 12),
      if (state == 'HELD')
        AppButton(
          label: 'Check-in',
          kind: AppButtonKind.outline,
          onPressed: () => _act(_api.checkinRequest),
        ),
      if (state == 'WAITING' || state == 'HELD')
        TextButton(
          onPressed: () => _act(_api.cancelRequest),
          child: const Text('Rời hàng chờ'),
        ),
      if (state == 'EXPIRED')
        TextButton(
          onPressed: () => setState(() {
            _queueTimer?.cancel();
            _poller?.cancel();
            _requestId = null;
            _jobId = null;
            _walkIn = null;
            _idempotencyKey = null;
          }),
          child: const Text('Vào hàng chờ lại'),
        ),
    ];
  }
}
