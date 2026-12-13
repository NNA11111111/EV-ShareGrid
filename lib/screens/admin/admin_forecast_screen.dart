import 'package:flutter/material.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../widgets/api_content.dart';
import '../../widgets/common.dart';
import '../../widgets/portal_data.dart';
import '../../widgets/web_shell.dart';
import 'admin_common.dart';

class AdminForecastScreen extends StatefulWidget {
  const AdminForecastScreen({super.key, this.client});
  final ApiClient? client;

  @override
  State<AdminForecastScreen> createState() => _AdminForecastScreenState();
}

class _AdminForecastScreenState extends PortalRowsState<AdminForecastScreen> {
  ApiClient get _api => widget.client ?? apiClient;
  int? _cluster;
  String _model = 'BEST';
  bool _includeSimulated = false;
  bool _running = false;
  PortalRow? _forecast;
  PortalRow? _training;
  Object? _error;
  int? _ms;

  @override
  Future<List<PortalRow>> loadRows() => _api.getAdminClusters();

  Future<void> _run(int id) async {
    if (_running) return;
    final timer = Stopwatch()..start();
    setState(() {
      _running = true;
      _forecast = null;
      _error = null;
    });
    try {
      final result = await _api.runForecast(
        id,
        _model,
        includeSimulated: _includeSimulated,
      );
      if (!mounted) return;
      setState(() {
        _forecast = result;
        _ms = timer.elapsedMilliseconds;
      });
    } catch (error) {
      if (mounted) setState(() => _error = error);
    } finally {
      if (mounted) setState(() => _running = false);
    }
  }

  Future<void> _train(int id) async {
    if (_running) return;
    setState(() {
      _running = true;
      _training = null;
      _error = null;
    });
    try {
      final result = await _api.trainForecast(
        id,
        includeSimulated: _includeSimulated,
      );
      if (mounted) setState(() => _training = result);
    } catch (error) {
      if (mounted) setState(() => _error = error);
    } finally {
      if (mounted) setState(() => _running = false);
    }
  }

  static String _num(Object? value) =>
      value is num ? value.toStringAsFixed(2).replaceAll('.', ',') : '—';

  static String _metrics(Object? metrics) {
    if (metrics is! Map) return 'Chưa có sai số holdout';
    return 'MAE ${_num(metrics['mae'])} · RMSE ${_num(metrics['rmse'])} lượt/giờ';
  }

  static String _label(Object? label) => label == 'SIMULATED'
      ? 'Nhãn: Dự báo · dữ liệu Mô phỏng'
      : 'Nhãn: Dự báo · từ lượt check-in thực tế';

  String _time(Object? value) {
    final time = DateTime.tryParse(value?.toString() ?? '');
    return time == null
        ? '—'
        : '${formatChargingDate(vietnamWallTime(time))} · ${formatVietnamTime(time)}';
  }

  @override
  Widget build(BuildContext context) {
    final forecast = _forecast;
    return WebShell(
      portal: Portal.admin,
      route: '/admin/forecast',
      title: 'Dự báo nhu cầu sạc',
      eyebrow: 'Quản trị',
      simulationLabel: 'Mô phỏng',
      children: [
        const MutedText(
          'Mô phỏng: dự báo số lượt sạc 24 giờ theo lịch sử check-in của '
          'cụm. Không dùng để điều khiển công suất.',
        ),
        dataPane((rows) {
          if (rows.isEmpty) {
            return const AppCard(child: MutedText('Chưa có cụm điều phối.'));
          }
          final id = _cluster ?? (rows.first['cluster_id'] as num).toInt();
          return AppCard(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                DropdownButtonFormField<int>(
                  initialValue: id,
                  decoration: const InputDecoration(labelText: 'Cụm'),
                  isExpanded: true,
                  items: [
                    for (final row in rows)
                      DropdownMenuItem(
                        value: (row['cluster_id'] as num).toInt(),
                        child: Text('${row['name']}'),
                      ),
                  ],
                  onChanged: _running
                      ? null
                      : (value) => setState(() => _cluster = value),
                ),
                const Gap(10),
                DropdownButtonFormField<String>(
                  initialValue: _model,
                  decoration: const InputDecoration(
                    labelText: 'Mô hình yêu cầu',
                  ),
                  items: [
                    for (final model in const [
                      'BEST',
                      'HOURLY_MEAN',
                      'RANDOM_FOREST',
                      'XGBOOST',
                    ])
                      DropdownMenuItem(value: model, child: Text(model)),
                  ],
                  onChanged: _running
                      ? null
                      : (value) => setState(() => _model = value!),
                ),
                const Gap(4),
                SwitchListTile(
                  key: const ValueKey('include-simulated'),
                  contentPadding: EdgeInsets.zero,
                  value: _includeSimulated,
                  title: const Text('Dùng lịch sử mô phỏng'),
                  subtitle: const Text(
                    'Thêm lượt check-in mô phỏng vào dữ liệu huấn luyện; kết quả mang nhãn Mô phỏng.',
                  ),
                  onChanged: _running
                      ? null
                      : (value) => setState(() => _includeSimulated = value),
                ),
                const Gap(8),
                Wrap(
                  spacing: 10,
                  runSpacing: 10,
                  children: [
                    WebBtn(
                      _running ? 'Đang chạy…' : 'Chạy dự báo AI',
                      primary: true,
                      onTap: _running ? null : () => _run(id),
                    ),
                    WebBtn(
                      'Huấn luyện lại mô hình',
                      onTap: _running ? null : () => _train(id),
                    ),
                  ],
                ),
              ],
            ),
          );
        }),
        if (_running) const LinearProgressIndicator(),
        if (_error case ApiException(code: 'FORECAST_NO_HISTORY'))
          AppCard(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const BoldText('Chưa có lịch sử check-in để dự báo'),
                const Gap(4),
                MutedText(
                  _includeSimulated
                      ? 'Cụm này chưa có lượt check-in nào, kể cả dữ liệu mô phỏng. Hãy nạp lịch sử mô phỏng (bước seed) rồi thử lại.'
                      : 'Cụm này chưa có lượt check-in thực tế. Bật "Dùng lịch sử mô phỏng" để thử mô hình với dữ liệu mô phỏng.',
                ),
                if (!_includeSimulated)
                  TextButton(
                    onPressed: _running
                        ? null
                        : () => setState(() {
                            _includeSimulated = true;
                            _error = null;
                          }),
                    child: const Text('Bật dữ liệu mô phỏng'),
                  ),
              ],
            ),
          )
        else if (_error != null)
          ApiErrorCard(error: _error!),
        if (_training != null)
          AppCard(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                BoldText(
                  'Đã huấn luyện ${_training!['trained_hours']} giờ lịch sử · Tốt nhất ${_training!['best_model']}',
                ),
                MutedText(_label(_training!['data_label'])),
                for (final row in portalRows(_training!['results']))
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    title: BoldText(
                      '${row['requested_model']} → ${row['model']}',
                    ),
                    trailing: MutedText(_metrics(row['metrics'])),
                  ),
              ],
            ),
          ),
        if (forecast != null)
          AppCard(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                BoldText(
                  'Cụm #${forecast['cluster_id']} · Mô hình thực tế ${forecast['model']} · $_ms ms',
                ),
                MutedText(_label(forecast['data_label'])),
                MutedText(_metrics(forecast['metrics'])),
                for (final warning
                    in (forecast['warnings'] as List? ?? const []))
                  InfoNote(warning.toString(), warn: true),
                for (final row in portalRows(forecast['predictions']))
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    title: BoldText(_time(row['hour_start'])),
                    trailing: MutedText('${row['pred_arrivals']} lượt'),
                  ),
              ],
            ),
          ),
      ],
    );
  }
}
