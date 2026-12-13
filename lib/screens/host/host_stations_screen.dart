import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';
import 'package:latlong2/latlong.dart';

import '../../data/api.dart';
import '../../widgets/api_content.dart';
import '../../widgets/location_picker.dart';
import '../../widgets/common.dart';
import '../../widgets/portal_data.dart';
import '../../widgets/source_badge.dart';
import '../../widgets/web_shell.dart';
import '../admin/admin_common.dart';
import 'service_status_dialog.dart';

class HostStationsScreen extends StatefulWidget {
  const HostStationsScreen({super.key, this.client});
  final ApiClient? client;

  @override
  State<HostStationsScreen> createState() => _HostStationsScreenState();
}

class _HostStationsScreenState extends PortalRowsState<HostStationsScreen> {
  ApiClient get _api => widget.client ?? apiClient;
  final _search = TextEditingController();
  String _filter = 'ALL';

  static const _filters = [
    ('ALL', 'Tất cả'),
    ('ACTIVE', 'Đang hoạt động'),
    ('PENDING', 'Chờ duyệt'),
    ('PAUSED', 'Bảo trì / ngừng'),
    ('CLOSED', 'Bị từ chối / khóa'),
  ];

  @override
  void dispose() {
    _search.dispose();
    super.dispose();
  }

  static String _fold(Object? value) => '${value ?? ''}'.toLowerCase();

  List<PortalRow> _visible(List<PortalRow> stations) {
    final query = _fold(_search.text.trim());
    bool statusMatches(PortalRow station) => switch (_filter) {
      'ACTIVE' => station['status'] == 'ACTIVE',
      'PENDING' => station['status'] == 'PENDING',
      'PAUSED' =>
        station['status'] == 'MAINTENANCE' || station['status'] == 'OFFLINE',
      'CLOSED' =>
        station['status'] == 'REJECTED' || station['status'] == 'LOCKED',
      _ => true,
    };
    bool textMatches(PortalRow station) =>
        query.isEmpty ||
        [
          station['name'],
          station['address'],
          station['province'],
          '#${station['station_id']}',
        ].any((value) => _fold(value).contains(query));
    return [
      for (final station in stations)
        if (statusMatches(station) && textMatches(station)) station,
    ]..sort(
      (a, b) => ((b['station_id'] as num?) ?? 0).compareTo(
        (a['station_id'] as num?) ?? 0,
      ),
    );
  }

  void _open(String path, Object? stationId) {
    if (stationId is num) HostStationMemory.stationId = stationId.toInt();
    context.go('$path?stationId=$stationId');
  }

  @override
  Future<List<PortalRow>> loadRows() => _api.getHostStations();

  Future<void> _create() async {
    final clusters = _api.getClusters();
    final form = await showDialog<PortalRow>(
      context: context,
      builder: (context) => _StationFormDialog(clusters: clusters),
    );
    if (!mounted || form == null) return;
    await perform(
      () => _api.createHostStation(form),
      (result) =>
          'Trạm #${result['station_id']} · '
          '${stationStatusLabel('${result['status']}')}',
    );
  }

  Future<void> _edit(PortalRow station) async {
    final id = (station['station_id'] as num).toInt();
    final changes = await showDialog<PortalRow>(
      context: context,
      builder: (context) => _StationFormDialog(initial: station),
    );
    if (!mounted || changes == null || changes.isEmpty) return;
    await perform(
      () => _api.updateHostStation(id, changes),
      (result) =>
          'Trạm #$id · ${stationStatusLabel('${result['status']}')} · '
          '${optimizationLabel(result)}',
    );
  }

  /// Whole-station ACTIVE ↔ MAINTENANCE/OFFLINE (`PATCH .../status`).
  Future<void> _changeStatus(PortalRow station, String status) async {
    final id = (station['station_id'] as num).toInt();
    final name = '${station['name']}';
    final confirmed = await showDialog<ServiceChange>(
      context: context,
      builder: (context) => ServiceStatusDialog(
        title: switch (status) {
          'ACTIVE' => 'Mở lại trạm $name?',
          'MAINTENANCE' => 'Đưa cả trạm $name vào bảo trì?',
          _ => 'Ngừng cả trạm $name?',
        },
        message: status == 'ACTIVE'
            ? 'Trạm nhận đặt lịch trở lại. Thao tác này tối ưu lại lịch của '
                  'cả cụm.'
            : 'Mọi yêu cầu đã đặt chưa bắt đầu sạc ở trạm sẽ bị hủy và người '
                  'dùng được thông báo; phiên đang sạc không bị ngắt. '
                  'Thao tác này tối ưu lại lịch của cả cụm.',
        askBackIn: status != 'ACTIVE',
      ),
    );
    if (!mounted || confirmed == null) return;
    final backIn = confirmed.backIn;
    await perform(
      () => _api.changeHostStationStatus(
        id,
        status,
        expectedBackAt: backIn == null ? null : DateTime.now().add(backIn),
      ),
      (result) {
        final affected = result['affected_request_ids'];
        final count = affected is List ? affected.length : 0;
        return 'Trạm #$id · ${stationStatusLabel('${result['status']}')} · '
            '${count > 0 ? '$count yêu cầu bị hủy · ' : ''}'
            '${optimizationLabel(result)}';
      },
    );
  }

  List<Widget> _stationActions(PortalRow station) {
    final status = '${station['status']}';
    final id = station['station_id'];
    Widget action(String label, VoidCallback onTap) =>
        TextButton(onPressed: working ? null : onTap, child: Text(label));
    return [
      if (status != 'LOCKED') action('Sửa trạm', () => _edit(station)),
      if (status == 'ACTIVE') ...[
        action('Bảo trì cả trạm', () => _changeStatus(station, 'MAINTENANCE')),
        action('Ngừng cả trạm', () => _changeStatus(station, 'OFFLINE')),
      ],
      if (status == 'MAINTENANCE' || status == 'OFFLINE')
        action('Mở lại trạm', () => _changeStatus(station, 'ACTIVE')),
      TextButton(
        onPressed: () => _open('/host/ports', id),
        child: const Text('Xem cổng'),
      ),
      TextButton(
        onPressed: () => _open('/host/schedule', id),
        child: const Text('Lịch sạc'),
      ),
      TextButton(
        onPressed: () => _open('/host/report', id),
        child: const Text('Báo cáo tháng'),
      ),
    ];
  }

  @override
  Widget build(BuildContext context) => WebShell(
    portal: Portal.host,
    route: '/host/stations',
    eyebrow: 'Cổng chủ trạm',
    title: 'Trạm của tôi',
    simulationLabel: null,
    actions: [
      WebBtn(
        'Đăng ký trạm mới',
        primary: true,
        onTap: working ? null : _create,
      ),
    ],
    children: [
      ...operationFeedback,
      dataPane((stations) {
        final visible = _visible(stations);
        return Column(
          children: [
            if (stations.isNotEmpty) ...[
              TextField(
                key: const ValueKey('host-station-search'),
                controller: _search,
                decoration: const InputDecoration(
                  labelText: 'Tìm theo tên, địa chỉ, tỉnh hoặc mã trạm',
                  prefixIcon: Icon(Icons.search),
                ),
                onChanged: (_) => setState(() {}),
              ),
              const Gap(8),
              Align(
                alignment: Alignment.centerLeft,
                child: Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  children: [
                    for (final (code, label) in _filters)
                      ChoiceChip(
                        label: Text(label),
                        selected: _filter == code,
                        onSelected: (_) => setState(() => _filter = code),
                      ),
                  ],
                ),
              ),
              const Gap(8),
              Align(
                alignment: Alignment.centerLeft,
                child: MutedText(
                  '${visible.length}/${stations.length} trạm · trạm mới nhất ở đầu',
                  size: 12,
                ),
              ),
              const Gap(8),
            ],
            if (stations.isEmpty)
              const AppCard(child: MutedText('Chưa có trạm đăng ký.'))
            else if (visible.isEmpty)
              const AppCard(child: MutedText('Không có trạm khớp bộ lọc.')),
            for (final station in visible)
              Padding(
                padding: const EdgeInsets.only(bottom: 12),
                child: AppCard(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      BoldText(
                        '#${station['station_id']} · ${station['name']}',
                      ),
                      MutedText(
                        '${station['address']} · '
                        '${stationStatusLabel('${station['status']}')} · '
                        'trần ${station['station_power_kw']} kW',
                      ),
                      if (expectedBackLabel(station['expected_back_at'])
                          case final eta?)
                        MutedText(eta),
                      StationSources(station),
                      Wrap(spacing: 4, children: _stationActions(station)),
                    ],
                  ),
                ),
              ),
          ],
        );
      }),
    ],
  );
}

/// Vietnamese label for a `charging_station.status`.
String stationStatusLabel(String status) => switch (status) {
  'PENDING' => 'Chờ duyệt',
  'ACTIVE' => 'Đang hoạt động',
  'MAINTENANCE' => 'Bảo trì',
  'OFFLINE' => 'Ngừng hoạt động',
  'REJECTED' => 'Bị từ chối',
  'LOCKED' => 'Bị khóa',
  final other => other,
};

/// Station registration form. Fields mirror `POST /host/stations`; the
/// station starts PENDING until an ADMIN approves it.
///
/// With [initial] it edits that station instead (`PATCH /host/stations/{id}`,
/// cluster fixed) and pops only the fields that changed.
class _StationFormDialog extends StatefulWidget {
  const _StationFormDialog({this.clusters, this.initial})
    : assert((clusters == null) != (initial == null));

  final Future<List<PortalRow>>? clusters;
  final PortalRow? initial;

  @override
  State<_StationFormDialog> createState() => _StationFormDialogState();
}

class _StationFormDialogState extends State<_StationFormDialog> {
  static const _vehicleTypes = {
    'ALL': 'Mọi loại xe',
    'CAR': 'Ô tô',
    'MOTORBIKE': 'Xe máy',
  };
  static final _hhmm = RegExp(r'^([01]\d|2[0-3]):[0-5]\d$');

  final _form = GlobalKey<FormState>();
  final _text = {
    for (final key in [
      'name',
      'address',
      'province',
      'open_time',
      'close_time',
      'station_power_kw',
      'service_fee_vnd',
      'lat',
      'lng',
      'max_session_minutes',
    ])
      key: TextEditingController(),
  };
  int? _clusterId;
  String _vehicleType = 'ALL';
  bool _is24h = true;

  bool get _editing => widget.initial != null;

  @override
  void initState() {
    super.initState();
    final initial = widget.initial;
    if (initial == null) {
      _text['province']!.text = 'Đà Nẵng';
      _text['service_fee_vnd']!.text = '0';
      return;
    }
    for (final entry in _text.entries) {
      final value = initial[entry.key];
      entry.value.text = value == null ? '' : _plain(value);
    }
    _vehicleType = _vehicleTypes.containsKey(initial['supported_vehicle_type'])
        ? '${initial['supported_vehicle_type']}'
        : 'ALL';
    _is24h = initial['is_24h'] != false;
  }

  /// `22.0` → `22`, so an untouched number compares equal to the original.
  static String _plain(Object value) =>
      value is num && value == value.round() ? '${value.round()}' : '$value';

  @override
  void dispose() {
    for (final controller in _text.values) {
      controller.dispose();
    }
    super.dispose();
  }

  String _value(String key) => _text[key]!.text.trim();

  Future<void> _pickOnMap() async {
    final lat = num.tryParse(_value('lat'));
    final lng = num.tryParse(_value('lng'));
    final point = await LocationPickerDialog.show(
      context,
      initial: lat == null || lng == null
          ? null
          : LatLng(lat.toDouble(), lng.toDouble()),
    );
    if (point == null || !mounted) return;
    setState(() {
      _text['lat']!.text = point.latitude.toStringAsFixed(6);
      _text['lng']!.text = point.longitude.toStringAsFixed(6);
    });
  }

  Widget _field(
    String key,
    String label, {
    bool number = false,
    bool optional = false,
    String? Function(String value)? check,
  }) => Padding(
    padding: const EdgeInsets.only(bottom: 12),
    child: TextFormField(
      controller: _text[key],
      decoration: InputDecoration(labelText: label),
      keyboardType: number
          ? const TextInputType.numberWithOptions(decimal: true)
          : null,
      validator: (raw) {
        final value = raw?.trim() ?? '';
        if (value.isEmpty) return optional ? null : 'Vui lòng nhập giá trị.';
        if (number && num.tryParse(value)?.isFinite != true) {
          return 'Vui lòng nhập số hợp lệ.';
        }
        return check?.call(value);
      },
    ),
  );

  void _submit() {
    if (!_form.currentState!.validate()) return;
    if (_editing) {
      Navigator.pop<PortalRow>(context, _changes(widget.initial!));
      return;
    }
    num? number(String key) => num.tryParse(_value(key));
    Navigator.pop<PortalRow>(context, {
      'cluster_id': _clusterId,
      'name': _value('name'),
      'address': _value('address'),
      'province': _value('province'),
      'supported_vehicle_type': _vehicleType,
      'is_24h': _is24h,
      if (!_is24h) ...{
        'open_time': _value('open_time'),
        'close_time': _value('close_time'),
      },
      'station_power_kw': number('station_power_kw'),
      'service_fee_vnd': number('service_fee_vnd'),
      'lat': ?number('lat'),
      'lng': ?number('lng'),
    });
  }

  /// Fields that differ from [initial]; the PATCH leaves the rest untouched.
  PortalRow _changes(PortalRow initial) {
    final changes = <String, dynamic>{};
    void text(String key) {
      final before = initial[key] == null ? '' : _plain(initial[key]);
      if (_value(key) != before) changes[key] = _value(key);
    }

    void number(String key) {
      final value = num.tryParse(_value(key));
      if (value != null && value != num.tryParse('${initial[key]}')) {
        changes[key] = value;
      }
    }

    text('name');
    text('address');
    text('province');
    if (_vehicleType != initial['supported_vehicle_type']) {
      changes['supported_vehicle_type'] = _vehicleType;
    }
    final was24h = initial['is_24h'] != false;
    if (_is24h != was24h) changes['is_24h'] = _is24h;
    if (!_is24h) {
      if (was24h) {
        changes['open_time'] = _value('open_time');
        changes['close_time'] = _value('close_time');
      } else {
        text('open_time');
        text('close_time');
      }
    }
    number('station_power_kw');
    number('service_fee_vnd');
    number('max_session_minutes');
    final lat = num.tryParse(_value('lat'));
    final lng = num.tryParse(_value('lng'));
    if (lat != null &&
        lng != null &&
        (lat != num.tryParse('${initial['lat']}') ||
            lng != num.tryParse('${initial['lng']}'))) {
      changes['lat'] = lat;
      changes['lng'] = lng;
    }
    return changes;
  }

  @override
  Widget build(BuildContext context) => _editing
      ? AlertDialog(
          title: Text('Sửa trạm #${widget.initial!['station_id']}'),
          scrollable: true,
          content: SizedBox(
            width: 420,
            child: Form(key: _form, child: _fields(const [])),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('Hủy'),
            ),
            FilledButton(onPressed: _submit, child: const Text('Lưu')),
          ],
        )
      : _createDialog();

  Widget _createDialog() => AlertDialog(
    title: const Text('Đăng ký trạm mới'),
    scrollable: true,
    content: SizedBox(
      width: 420,
      child: FutureBuilder<List<PortalRow>>(
        future: widget.clusters,
        builder: (context, snapshot) {
          if (snapshot.hasError) return ApiErrorCard(error: snapshot.error!);
          final clusters = snapshot.data;
          if (clusters == null) return const LinearProgressIndicator();
          if (clusters.isEmpty) {
            return const MutedText(
              'Chưa có cụm điều phối nào đang hoạt động. Liên hệ ADMIN.',
            );
          }
          _clusterId ??= (clusters.first['cluster_id'] as num).toInt();
          return Form(key: _form, child: _fields(clusters));
        },
      ),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('Hủy'),
      ),
      FutureBuilder<List<PortalRow>>(
        future: widget.clusters,
        builder: (context, snapshot) => FilledButton(
          onPressed: snapshot.data?.isNotEmpty == true ? _submit : null,
          child: const Text('Gửi'),
        ),
      ),
    ],
  );

  Widget _fields(List<PortalRow> clusters) => Column(
    mainAxisSize: MainAxisSize.min,
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      if (_editing)
        Padding(
          padding: const EdgeInsets.only(bottom: 12),
          child: MutedText(
            'Cụm #${widget.initial!['cluster_id']} · '
            '${stationStatusLabel('${widget.initial!['status']}')}'
            '${widget.initial!['status'] == 'REJECTED' ? ' · lưu sẽ gửi duyệt lại' : ''}',
          ),
        )
      else
        Padding(
          padding: const EdgeInsets.only(bottom: 12),
          child: DropdownButtonFormField<int>(
            initialValue: _clusterId,
            isExpanded: true,
            decoration: const InputDecoration(labelText: 'Cụm điều phối'),
            items: [
              for (final cluster in clusters)
                DropdownMenuItem(
                  value: (cluster['cluster_id'] as num).toInt(),
                  child: Text('${cluster['name']}'),
                ),
            ],
            onChanged: (id) => setState(() => _clusterId = id),
          ),
        ),
      _field('name', 'Tên trạm'),
      _field('address', 'Địa chỉ'),
      _field('province', 'Tỉnh/thành'),
      Padding(
        padding: const EdgeInsets.only(bottom: 12),
        child: DropdownButtonFormField<String>(
          initialValue: _vehicleType,
          isExpanded: true,
          decoration: const InputDecoration(labelText: 'Loại xe phục vụ'),
          items: [
            for (final entry in _vehicleTypes.entries)
              DropdownMenuItem(value: entry.key, child: Text(entry.value)),
          ],
          onChanged: (value) => setState(() => _vehicleType = value!),
        ),
      ),
      SwitchListTile(
        contentPadding: EdgeInsets.zero,
        title: const Text('Mở cửa 24 giờ'),
        value: _is24h,
        onChanged: (value) => setState(() => _is24h = value),
      ),
      if (!_is24h) ...[
        _field(
          'open_time',
          'Giờ mở cửa (HH:MM)',
          check: (value) => _hhmm.hasMatch(value)
              ? null
              : 'Nhập giờ dạng HH:MM, ví dụ 06:00.',
        ),
        _field(
          'close_time',
          'Giờ đóng cửa (HH:MM)',
          check: (value) {
            if (!_hhmm.hasMatch(value)) {
              return 'Nhập giờ dạng HH:MM, ví dụ 22:00.';
            }
            return value == _value('open_time')
                ? 'Giờ đóng phải khác giờ mở (hoặc bật Mở cửa 24 giờ).'
                : null;
          },
        ),
      ],
      _field(
        'station_power_kw',
        'Trần công suất trạm (kW)',
        number: true,
        check: (value) => num.parse(value) > 0
            ? null
            : 'Trần công suất phải lớn hơn 0 (không phải tổng công suất cổng).',
      ),
      _field(
        'service_fee_vnd',
        'Phí dịch vụ (đ/phiên)',
        number: true,
        check: (value) =>
            num.parse(value) >= 0 ? null : 'Phí dịch vụ không được âm.',
      ),
      if (_editing)
        _field(
          'max_session_minutes',
          'Thời lượng phiên tối đa (phút)',
          number: true,
          check: (value) {
            final minutes = int.tryParse(value);
            return minutes != null && minutes >= 15 && minutes <= 1440
                ? null
                : 'Nhập số phút nguyên trong khoảng 15–1440.';
          },
        ),
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton.icon(
          key: const ValueKey('pick-location-on-map'),
          onPressed: _pickOnMap,
          icon: const Icon(Icons.map_outlined, size: 18),
          label: const Text('Chọn vị trí trên bản đồ'),
        ),
      ),
      _field(
        'lat',
        'Vĩ độ · cần khi duyệt trạm',
        number: true,
        optional: true,
        check: (value) => num.parse(value).abs() <= 90
            ? (_value('lng').isEmpty ? 'Nhập cả kinh độ.' : null)
            : 'Vĩ độ trong khoảng -90…90.',
      ),
      _field(
        'lng',
        'Kinh độ · cần khi duyệt trạm',
        number: true,
        optional: true,
        check: (value) => num.parse(value).abs() <= 180
            ? (_value('lat').isEmpty ? 'Nhập cả vĩ độ.' : null)
            : 'Kinh độ trong khoảng -180…180.',
      ),
    ],
  );
}
