import 'package:flutter/material.dart';

import '../../data/api.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/portal_data.dart';
import '../../widgets/source_badge.dart';
import '../../widgets/web_shell.dart';
import '../host/host_stations_screen.dart' show stationStatusLabel;

/// A2 – Kiểm duyệt trạm: duyệt, gỡ duyệt, từ chối (PENDING), khóa / mở khóa.
class AdminReviewScreen extends StatefulWidget {
  const AdminReviewScreen({super.key, this.client});
  final ApiClient? client;

  @override
  State<AdminReviewScreen> createState() => _AdminReviewScreenState();
}

class _AdminReviewScreenState extends PortalRowsState<AdminReviewScreen> {
  ApiClient get _api => widget.client ?? apiClient;

  /// null = every status, including REJECTED and LOCKED.
  String? _status = 'PENDING';

  @override
  Future<List<PortalRow>> loadRows() => _api.getAdminStations(_status);

  static int _id(PortalRow station) => (station['station_id'] as num).toInt();

  static String _describe(PortalRow result) {
    final affected = result['affected_request_ids'];
    final count = affected is List ? affected.length : 0;
    final job = result.containsKey('job_id') || result.containsKey('reoptimize')
        ? ' · ${optimizationLabel(result)}'
        : '';
    return 'Trạm #${result['station_id']} · '
        '${stationStatusLabel('${result['status']}')}'
        '${count > 0 ? ' · $count yêu cầu bị hủy' : ''}$job';
  }

  Future<void> _verify(PortalRow station, bool value) =>
      perform(() => _api.verifyStation(_id(station), value), _describe);

  static List<PortalRow> _warnings(PortalRow station) =>
      portalRows(station['review_warnings']);

  static bool _blocked(PortalRow station) =>
      _warnings(station).any((warning) => warning['blocking'] == true);

  Future<void> _approve(PortalRow station) async {
    final warnings = _warnings(station);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        key: const ValueKey('approve-station-dialog'),
        title: Text('Duyệt và kích hoạt trạm #${_id(station)}?'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            BoldText('${station['name']}'),
            MutedText('${station['address']} · ${station['province'] ?? ''}'),
            MutedText(
              'Cụm #${station['cluster_id']}'
              '${station['cluster_name'] == null ? '' : ' ${station['cluster_name']}'}'
              ' · trần trạm ${station['station_power_kw']} kW'
              ' · ${station['active_port_count'] ?? 0} cổng hoạt động',
            ),
            const Gap(8),
            const Text(
              'Trạm sẽ hiện trên bản đồ và nhận đặt lịch ngay; cụm sẽ được '
              'tối ưu lại.',
            ),
            for (final warning in warnings) ...[
              const Gap(6),
              Text(
                '${warning['message']}',
                style: const TextStyle(color: AppColors.warning),
              ),
            ],
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(dialogContext, false),
            child: const Text('Để sau'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(dialogContext, true),
            child: const Text('Duyệt & kích hoạt'),
          ),
        ],
      ),
    );
    if (!mounted || confirmed != true) return;
    await _verify(station, true);
  }

  Future<String?> _askReason(String title) async {
    final form = await askPortalFields(context, title, const {
      'reason': PortalField('Lý do'),
    });
    return form?['reason'];
  }

  Future<void> _reject(PortalRow station) async {
    final reason = await _askReason('Từ chối trạm #${_id(station)}');
    if (!mounted || reason == null) return;
    await perform(() => _api.rejectStation(_id(station), reason), _describe);
  }

  Future<void> _lock(PortalRow station) async {
    final reason = await _askReason(
      'Khóa trạm #${_id(station)} · request đã đặt sẽ bị hủy',
    );
    if (!mounted || reason == null) return;
    await perform(() => _api.lockStation(_id(station), reason), _describe);
  }

  List<Widget> _actions(PortalRow station) {
    final status = station['status'];
    final located = station['lat'] != null && station['lng'] != null;
    Widget action(String label, VoidCallback onTap, {bool primary = false}) =>
        primary
        ? FilledButton(onPressed: working ? null : onTap, child: Text(label))
        : TextButton(onPressed: working ? null : onTap, child: Text(label));
    return [
      if (status == 'PENDING' && located && !_blocked(station))
        action('Duyệt & kích hoạt', () => _approve(station), primary: true),
      if (status == 'PENDING') action('Từ chối', () => _reject(station)),
      if (status == 'ACTIVE' && station['verified'] == true)
        action('Gỡ duyệt · chuyển về chờ duyệt', () => _verify(station, false)),
      if (status == 'LOCKED')
        action('Mở khóa', () => _verify(station, true))
      else
        action('Khóa trạm', () => _lock(station)),
    ];
  }

  @override
  Widget build(BuildContext context) => WebShell(
    portal: Portal.admin,
    route: '/admin/review',
    title: 'Duyệt trạm',
    eyebrow: 'Quản trị',
    simulationLabel: null,
    children: [
      Wrap(
        spacing: 8,
        children: [
          for (final (status, label) in const [
            ('PENDING', 'Chờ duyệt'),
            ('ACTIVE', 'Đang hoạt động'),
            (null, 'Tất cả'),
          ])
            FilterChip(
              label: Text(label),
              selected: _status == status,
              onSelected: working
                  ? null
                  : (_) {
                      if (_status == status) return;
                      _status = status;
                      refresh();
                    },
            ),
        ],
      ),
      ...operationFeedback,
      dataPane(
        (rows) => Column(
          children: [
            if (rows.isEmpty)
              const AppCard(child: MutedText('Chưa có trạm ở trạng thái này.')),
            for (final station in rows)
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
                        '${station['address']} · Cụm #${station['cluster_id']} · '
                        '${stationStatusLabel('${station['status']}')}',
                      ),
                      if (station['lat'] != null && station['lng'] != null)
                        MutedText(
                          'Tọa độ tham khảo · ${station['lat']}, ${station['lng']}',
                        ),
                      for (final warning in _warnings(station))
                        Text(
                          '${warning['message']}',
                          style: TextStyle(
                            fontSize: 13,
                            color: warning['blocking'] == true
                                ? AppColors.red
                                : AppColors.warning,
                          ),
                        ),
                      if (station['review_warnings'] == null &&
                          (station['lat'] == null || station['lng'] == null))
                        const MutedText('Cần đủ vĩ độ và kinh độ để duyệt.'),
                      StationSources(station),
                      Wrap(spacing: 8, children: _actions(station)),
                    ],
                  ),
                ),
              ),
          ],
        ),
      ),
    ],
  );
}
