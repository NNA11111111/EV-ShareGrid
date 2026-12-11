import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../data/file_save.dart';
import '../../theme.dart';
import '../../widgets/api_content.dart';
import '../../widgets/common.dart';
import '../../widgets/portal_data.dart';
import '../../widgets/web_shell.dart';
import '../admin/admin_common.dart';

/// H4 – Báo cáo tháng của một trạm (`GET /host/reports/monthly`) và tải CSV.
class HostReportScreen extends StatefulWidget {
  const HostReportScreen({super.key, this.stationId, this.month, this.client});

  final int? stationId;

  /// `YYYY-MM`; defaults to the current month in Vietnam time.
  final String? month;
  final ApiClient? client;

  @override
  State<HostReportScreen> createState() => _HostReportScreenState();
}

class _HostReportScreenState extends PortalRowsState<HostReportScreen> {
  static final _monthPattern = RegExp(r'^\d{4}-(0[1-9]|1[0-2])$');

  ApiClient get _api => widget.client ?? apiClient;
  late final String _month = _validMonth(widget.month);
  (int, String)? _reportKey;
  Future<Map<String, dynamic>>? _report;

  @override
  Future<List<PortalRow>> loadRows() => _api.getHostStations();

  static String _monthOf(DateTime instant) {
    final local = vietnamWallTime(instant);
    return '${local.year}-${local.month.toString().padLeft(2, '0')}';
  }

  static String _validMonth(String? month) =>
      month != null && _monthPattern.hasMatch(month)
      ? month
      : _monthOf(DateTime.now());

  /// The last 12 months (Vietnam time), newest first, plus [_month].
  List<String> get _months {
    final now = vietnamWallTime(DateTime.now());
    final months = [
      for (var i = 0; i < 12; i++)
        _monthOf(DateTime.utc(now.year, now.month - i, 15)),
    ];
    if (!months.contains(_month)) months.insert(0, _month);
    return months;
  }

  Future<Map<String, dynamic>> _reportFor(int stationId) {
    final key = (stationId, _month);
    if (_reportKey != key || _report == null) {
      _reportKey = key;
      _report = _api.getHostMonthlyReport(stationId, _month);
    }
    return _report!;
  }

  void _go({required int stationId, String? month}) =>
      context.go('/host/report?stationId=$stationId&month=${month ?? _month}');

  Future<void> _downloadCsv(int stationId) {
    final filename = 'bao-cao-tram-$stationId-$_month.csv';
    return perform(
      () async {
        final csv = await _api.getHostMonthlyReportCsv(stationId, _month);
        return {'downloaded': await saveTextFile(filename, csv)};
      },
      (result) => result['downloaded'] == true
          ? 'Đã tải $filename'
          : 'Thiết bị không tải tệp được: đã chép nội dung $filename '
                'vào bộ nhớ tạm',
    );
  }

  @override
  Widget build(BuildContext context) => WebShell(
    portal: Portal.host,
    route: '/host/report',
    eyebrow: 'Cổng chủ trạm',
    title: 'Báo cáo tháng',
    simulationLabel: null,
    children: [
      ...operationFeedback,
      dataPane((stations) {
        if (stations.isEmpty) {
          return const AppCard(
            child: MutedText('Chưa có trạm của tài khoản này.'),
          );
        }
        final station = widget.stationId == null
            ? stations.first
            : stations
                  .where((row) => row['station_id'] == widget.stationId)
                  .firstOrNull;
        if (station == null) {
          return AppCard(
            child: TextButton(
              onPressed: () => context.go('/host/stations'),
              child: const Text(
                'Trạm không thuộc tài khoản này · Quay về danh sách',
              ),
            ),
          );
        }
        final stationId = (station['station_id'] as num).toInt();
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Wrap(
              spacing: 12,
              runSpacing: 12,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                SizedBox(
                  width: 320,
                  child: PortalStationPicker(
                    stations: stations,
                    stationId: stationId,
                    onChanged: (id) => _go(stationId: id),
                  ),
                ),
                SizedBox(
                  width: 180,
                  child: DropdownButtonFormField<String>(
                    initialValue: _month,
                    isExpanded: true,
                    decoration: const InputDecoration(labelText: 'Tháng'),
                    items: [
                      for (final month in _months)
                        DropdownMenuItem(value: month, child: Text(month)),
                    ],
                    onChanged: (month) {
                      if (month != null) {
                        _go(stationId: stationId, month: month);
                      }
                    },
                  ),
                ),
                WebBtn(
                  'Tải CSV',
                  icon: Icons.download_outlined,
                  onTap: working ? null : () => _downloadCsv(stationId),
                ),
              ],
            ),
            const Gap(16),
            FutureBuilder<Map<String, dynamic>>(
              future: _reportFor(stationId),
              builder: (context, snapshot) {
                if (snapshot.hasError) {
                  return ApiErrorCard(
                    error: snapshot.error!,
                    onRetry: () => setState(() => _report = null),
                  );
                }
                final report = snapshot.data;
                if (report == null) return const LinearProgressIndicator();
                return _ReportView(report: report);
              },
            ),
          ],
        );
      }),
    ],
  );
}

class _ReportView extends StatelessWidget {
  const _ReportView({required this.report});

  final Map<String, dynamic> report;

  Map<String, dynamic> _part(String key) => report[key] is Map
      ? Map<String, dynamic>.from(report[key] as Map)
      : const {};

  static String _n(Object? value) {
    if (value is! num) return '—';
    return value == value.roundToDouble() ? vnInt(value) : vnDec(value, 1);
  }

  static String _pct(Object? rate) =>
      rate is num ? '${_n((rate * 1000).round() / 10)}%' : '—';

  @override
  Widget build(BuildContext context) {
    final requests = _part('requests');
    final energy = _part('energy');
    final cost = _part('cost');
    final peak = _part('peak');
    final onTime = _part('on_time');
    final noShow = _part('no_show');
    final fee = _part('service_fee');
    final simulated = report['is_simulated'] == true;
    final peakAt = DateTime.tryParse('${peak['peak_slot_start']}');
    final withoutReference = cost['requests_without_reference'];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (simulated)
          AppCard(
            child: Row(
              children: [
                const SimTag(text: 'Mô phỏng'),
                const Gap(8),
                Expanded(
                  child: MutedText(
                    '${report['simulated_note'] ?? 'Mô phỏng: số liệu ước tính theo lịch.'}',
                  ),
                ),
              ],
            ),
          ),
        const Gap(12),
        AutoGrid(
          minWidth: 220,
          children: [
            WebKpi(
              'Yêu cầu trong tháng',
              _n(requests['total']),
              note:
                  'Hoàn thành ${_n(requests['done'])} · '
                  'Không đến ${_n(requests['no_show'])} · '
                  'Hủy ${_n(requests['cancelled'])} · '
                  'Thất bại ${_n(requests['failed'])} · '
                  'Đang mở ${_n(requests['open'])}',
            ),
            WebKpi(
              'Điện năng đã nạp',
              '${_n(energy['total_kwh'])} kWh',
              note:
                  '${_n(energy['sessions'])} phiên'
                  '${energy['is_simulated'] == true ? ' · Mô phỏng' : ''}',
            ),
            WebKpi(
              'Tiết kiệm so với Sạc ngay',
              '${_n(cost['savings_vnd'])} đ',
              note:
                  'Theo lịch ${_n(cost['scheduled_cost_vnd'])} đ · '
                  'Sạc ngay ${_n(cost['charge_now_cost_vnd'])} đ',
            ),
            WebKpi(
              'Đỉnh công suất',
              '${_n(peak['peak_kw'])} kW',
              note:
                  'Đỉnh ${_n(peak['peak_kw'])} kW theo lịch'
                  '${peakAt == null ? '' : ' lúc ${formatVietnamTime(peakAt)} ${formatChargingDate(vietnamWallTime(peakAt))}'}'
                  ' · ${_n(peak['peak_pct_of_cap'])}% trần '
                  '${_n(peak['station_power_kw'])} kW · '
                  '${_n(peak['slots_over_cap'])} slot vượt trần',
            ),
            WebKpi(
              'Tỷ lệ đúng hạn',
              _pct(onTime['rate']),
              note: '${_n(onTime['on_time'])}/${_n(onTime['done'])} phiên DONE',
            ),
            WebKpi(
              'Tỷ lệ NO_SHOW',
              _pct(noShow['rate']),
              note: '${_n(noShow['count'])}/${_n(requests['total'])} yêu cầu',
            ),
            WebKpi('Phí dịch vụ', '—', note: '${fee['note'] ?? ''}'),
          ],
        ),
        const Gap(12),
        if (cost['method'] != null) MutedText('${cost['method']}', size: 12),
        if (withoutReference is num && withoutReference > 0)
          MutedText(
            '${_n(withoutReference)} yêu cầu không còn lịch nên không có mốc '
            'Sạc ngay, không tính vào tiết kiệm.',
            size: 12,
          ),
      ],
    );
  }
}
