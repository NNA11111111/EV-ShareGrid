import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../data/api.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/portal_data.dart';
import '../../widgets/source_badge.dart';
import '../../widgets/web_shell.dart';
import 'admin_common.dart';

class AdminClustersScreen extends StatefulWidget {
  const AdminClustersScreen({super.key, this.client});
  final ApiClient? client;

  @override
  State<AdminClustersScreen> createState() => _AdminClustersScreenState();
}

class _AdminClustersScreenState extends PortalRowsState<AdminClustersScreen> {
  ApiClient get _api => widget.client ?? apiClient;

  @override
  Future<List<PortalRow>> loadRows() => _api.getAdminClusters();

  Future<void> _edit(PortalRow cluster) async {
    final id = (cluster['cluster_id'] as num).toInt();
    final form = await askPortalFields(context, 'Công suất lưới cụm #$id', {
      'grid_limit_kw': PortalField(
        'Giới hạn công suất (kW)',
        initial: cluster['grid_limit_kw'].toString(),
        isNumber: true,
      ),
    });
    if (!mounted || form == null) return;
    await perform(
      () => _api.updateClusterLimit(id, double.parse(form['grid_limit_kw']!)),
      (result) =>
          'Cụm #$id · ${result['grid_limit_kw']} kW · ${optimizationLabel(result)}',
    );
  }

  /// Set after a cluster is created: it has no tariff, so bookings and
  /// station approval there fail until the ADMIN configures one.
  bool _needsTariff = false;

  Future<void> _create() async {
    final form = await askPortalFields(context, 'Tạo cụm điều phối', const {
      'name': PortalField('Tên cụm'),
      'province': PortalField('Tỉnh/thành', initial: 'Đà Nẵng'),
      'grid_limit_kw': PortalField('Trần công suất cụm (kW)', isNumber: true),
      'centroid_lat': PortalField(
        'Vĩ độ tâm cụm (tùy chọn)',
        isNumber: true,
        optional: true,
      ),
      'centroid_lng': PortalField(
        'Kinh độ tâm cụm (tùy chọn)',
        isNumber: true,
        optional: true,
      ),
    });
    if (!mounted || form == null) return;
    setState(() => _needsTariff = false);
    await perform(
      () async {
        final result = await _api.createCluster({
          'name': form['name'],
          'province': form['province'],
          'grid_limit_kw': num.parse(form['grid_limit_kw']!),
          for (final key in ['centroid_lat', 'centroid_lng'])
            if (form[key]!.isNotEmpty) key: num.parse(form[key]!),
        });
        if (mounted) {
          setState(() => _needsTariff = result['tariff_configured'] != true);
        }
        return result;
      },
      (result) =>
          'Cụm #${result['cluster_id']} · ${result['name']} · '
          '${vnInt(result['grid_limit_kw'] as num)} kW'
          '${result['tariff_configured'] == true ? '' : ' · chưa có biểu giá'}',
    );
  }

  @override
  Widget build(BuildContext context) => WebShell(
    portal: Portal.admin,
    route: '/admin/clusters',
    title: 'Cụm điều phối',
    eyebrow: 'Quản trị',
    simulationLabel: null,
    actions: [
      WebBtn('Tạo cụm', primary: true, onTap: working ? null : _create),
    ],
    children: [
      ...operationFeedback,
      if (_needsTariff)
        AppCard(
          child: Row(
            children: [
              const Expanded(
                child: MutedText(
                  'Cụm mới chưa có biểu giá: chưa duyệt trạm hay đặt lịch '
                  'được trong cụm này.',
                ),
              ),
              TextButton(
                onPressed: () => context.go('/admin/tariff'),
                child: const Text('Cấu hình biểu giá'),
              ),
            ],
          ),
        ),
      dataPane(
        (rows) => Column(
          children: [
            if (rows.isEmpty)
              const AppCard(child: MutedText('Chưa có cụm điều phối.')),
            for (final row in rows)
              Padding(
                padding: const EdgeInsets.only(bottom: 12),
                child: AppCard(
                  child: ListTile(
                    contentPadding: EdgeInsets.zero,
                    title: BoldText('#${row['cluster_id']} · ${row['name']}'),
                    subtitle: SourcedValue(
                      '${row['status']} · Giới hạn lưới ${row['grid_limit_kw']} kW',
                      // Trần cụm là cấu hình dự án, không phải số đo của EVN.
                      row['grid_limit_source'] ?? 'CONFIG',
                    ),
                    trailing: row['status'] == 'ACTIVE'
                        ? TextButton(
                            onPressed: working ? null : () => _edit(row),
                            child: const Text('Chỉnh công suất'),
                          )
                        : null,
                  ),
                ),
              ),
          ],
        ),
      ),
    ],
  );
}
