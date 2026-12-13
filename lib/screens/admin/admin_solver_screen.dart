import 'package:flutter/material.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../theme.dart';
import '../../widgets/api_content.dart';
import '../../widgets/common.dart';
import '../../widgets/portal_data.dart';
import '../../widgets/web_shell.dart';
import 'admin_common.dart';

/// A4 – Giám sát vận hành & hàng đợi: `GET /admin/jobs` (optimization_job,
/// outbox theo cụm) và `GET /admin/runs` (optimization_run vận hành).
class AdminSolverScreen extends StatefulWidget {
  const AdminSolverScreen({super.key, this.client});
  final ApiClient? client;

  @override
  State<AdminSolverScreen> createState() => _AdminSolverScreenState();
}

typedef _Monitoring = ({PortalRow jobs, PortalRow runs});

class _AdminSolverScreenState extends State<AdminSolverScreen> {
  ApiClient get _api => widget.client ?? apiClient;
  late Future<_Monitoring> _data = _load();

  Future<_Monitoring> _load() async {
    // Future.wait rethrows the first ApiException so its message is shown.
    final [jobs, runs] = await Future.wait([
      _api.getAdminJobs(),
      _api.getAdminRuns(),
    ]);
    return (jobs: jobs, runs: runs);
  }

  void _reload() => setState(() {
    _data = _load();
  });

  static int? _int(Object? value) => value is num ? value.toInt() : null;

  static String _count(Object? value) => switch (_int(value)) {
    null => '—',
    final n => vnInt(n),
  };

  /// solve_ms do AI báo: mili giây dưới 1 giây, giây từ 1 giây trở lên.
  static String _duration(Object? ms) => switch (ms) {
    num v when v >= 1000 => '${vnDec(v / 1000, 2)} s',
    num v => '${vnInt(v)} ms',
    _ => '—',
  };

  static String _time(Object? value) {
    final time = DateTime.tryParse(value?.toString() ?? '');
    if (time == null) return '—';
    final wall = vietnamWallTime(time);
    final today = vietnamWallTime(DateTime.now());
    if (wall.year == today.year &&
        wall.month == today.month &&
        wall.day == today.day) {
      return formatVietnamTime(time);
    }
    final day =
        '${wall.day.toString().padLeft(2, '0')}/'
        '${wall.month.toString().padLeft(2, '0')}'
        '${wall.year == today.year ? '' : '/${wall.year}'}';
    return '$day ${formatVietnamTime(time)}';
  }

  static Widget? _staleWarning(List<PortalRow> queue) {
    final now = DateTime.now();
    final stale = [
      for (final row in queue)
        if (DateTime.tryParse('${row['oldest_pending_at']}') case final oldest?
            when now.difference(oldest) > const Duration(hours: 1))
          '${row['cluster_name'] ?? 'Cụm #${row['cluster_id']}'} '
              '(từ ${_time(row['oldest_pending_at'])})',
    ];
    if (stale.isEmpty) return null;
    return Container(
      key: const ValueKey('stale-events-warning'),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.warningBg,
        border: Border.all(color: AppColors.warning.withValues(alpha: .4)),
        borderRadius: BorderRadius.circular(14),
      ),
      child: Text(
        'Có event chờ hơn 1 giờ chưa được xử lý: ${stale.join(' · ')}. '
        'Kiểm tra worker và hàng đợi tối ưu.',
        style: AppFonts.body(
          size: 13,
          weight: FontWeight.w600,
          color: AppColors.warning,
        ),
      ),
    );
  }

  static String _version(Object? value) =>
      _int(value) == null ? '—' : 'v${_int(value)}';

  /// `fallback_reason` của optimization_run (FallbackReason của AI Engine).
  static const _fallbackReasons = {
    'THRESHOLD_EXCEEDED': 'số request vượt ngưỡng của bộ giải chính',
    'TIME_BUDGET_EXHAUSTED': 'bộ giải chính hết thời gian cho phép',
    'SEED_NOT_IMPROVED': 'bộ giải chính không cải thiện được nghiệm ban đầu',
    'SOLVER_ERROR': 'bộ giải chính gặp lỗi',
  };

  /// Cảnh báo khi outbox có event DEAD: thay đổi của người dùng chưa được
  /// phản ánh vào lịch và worker không tự thử lại nữa (CLAUDE.md §8).
  Widget? _deadWarning(PortalRow totals, List<PortalRow> queue) {
    final dead = _int(totals['dead_events']) ?? 0;
    if (dead <= 0) return null;
    final clusters = [
      for (final row in queue)
        if ((_int(row['dead_events']) ?? 0) > 0)
          '${row['cluster_name'] ?? 'Cụm #${row['cluster_id']}'}: '
              '${_count(row['dead_events'])}',
    ].join(' · ');
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.redBg,
        border: Border.all(color: AppColors.red.withValues(alpha: .4)),
        borderRadius: BorderRadius.circular(14),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Icon(Icons.error_outline, color: AppColors.red, size: 20),
          const Gap(10),
          Expanded(
            child: Text(
              '${_count(dead)} event hết lượt thử (DEAD) chưa được xếp lịch'
              '${clusters.isEmpty ? '' : ' – $clusters'}. Kiểm tra AI Engine '
              'và worker rồi tối ưu lại cụm.',
              style: AppFonts.body(
                size: 13,
                weight: FontWeight.w600,
                color: AppColors.red,
              ),
            ),
          ),
        ],
      ),
    );
  }

  PortalRow _map(Object? value) =>
      value is Map ? Map<String, dynamic>.from(value) : const {};

  @override
  Widget build(BuildContext context) => WebShell(
    portal: Portal.admin,
    route: '/admin/solver',
    eyebrow: 'Quản trị · optimization_job & optimization_run',
    title: 'Giám sát solver & hàng đợi',
    simulationLabel: null,
    actions: [WebBtn('Tải lại', icon: Icons.refresh, onTap: _reload)],
    children: [
      FutureBuilder<_Monitoring>(
        future: _data,
        builder: (context, snapshot) {
          if (snapshot.hasError) {
            return ApiErrorCard(error: snapshot.error!, onRetry: _reload);
          }
          final data = snapshot.data;
          if (data == null) return const LinearProgressIndicator();
          return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: _content(data),
          );
        },
      ),
    ],
  );

  List<Widget> _content(_Monitoring data) {
    final totals = _map(data.jobs['totals']);
    final summary = _map(data.runs['summary']);
    final queue = portalRows(data.jobs['queue']);
    final jobs = portalRows(data.jobs['jobs']);
    final runs = portalRows(data.runs['runs']);
    final clusterNames = {
      for (final row in queue)
        _int(row['cluster_id']): row['cluster_name']?.toString(),
    };
    final byStatus = _map(
      summary['by_status'],
    ).entries.map((e) => '${e.key} ${e.value}').join(' · ');
    final deadWarning = _deadWarning(totals, queue);
    final staleWarning = _staleWarning(queue);
    return [
      if (deadWarning != null) ...[deadWarning, const Gap(16)],
      if (staleWarning != null) ...[staleWarning, const Gap(16)],
      AutoGrid(
        minWidth: 200,
        children: [
          WebKpi(
            'Độ sâu hàng đợi',
            _count(totals['queue_depth']),
            note:
                '${_count(totals['pending_events'])} chờ · '
                '${_count(totals['retrying_events'])} thử lại · '
                '${_count(totals['dead_events'])} event hết lượt thử',
          ),
          WebKpi(
            'Job chờ / đang chạy',
            '${_count(totals['queued_jobs'])} / ${_count(totals['running_jobs'])}',
            note: 'Job lỗi chưa xếp lại: ${_count(totals['failed_jobs'])}',
            noteColor: (_int(totals['failed_jobs']) ?? 0) > 0
                ? AppColors.red
                : null,
          ),
          WebKpi(
            'FALLBACK / tổng run',
            '${_count(summary['fallback_count'])} / ${_count(summary['total_runs'])}',
            note: byStatus.isEmpty ? 'Chưa có lượt tối ưu' : byStatus,
          ),
          WebKpi(
            'solve_ms trung bình',
            _duration(summary['avg_solve_ms']),
            note:
                'Cao nhất ${_duration(summary['max_solve_ms'])} · '
                'do AI báo, không gồm độ trễ API',
          ),
        ],
      ),
      const Gap(20),
      WebCard(
        title: 'Hàng đợi theo cụm',
        trailing: MutedText('Cập nhật ${_time(data.jobs['as_of'])}', size: 12),
        children: [
          if (queue.isEmpty)
            const MutedText('Chưa có cụm điều phối.')
          else
            _table(
              width: 900,
              columns: const [
                'Cụm',
                'Độ sâu',
                'Job chờ',
                'Đang chạy',
                'Job lỗi',
                'Event chờ',
                'Thử lại',
                'Hết lượt',
                'Event cũ nhất',
              ],
              flex: const [14, 5, 5, 5, 5, 5, 5, 5, 7],
              rows: [
                for (final row in queue)
                  [
                    cellText('${row['cluster_name'] ?? '—'}', bold: true),
                    cellText(_count(row['queue_depth']), bold: true),
                    cellText(_count(row['queued_jobs'])),
                    cellText(_count(row['running_jobs'])),
                    cellText(_count(row['failed_jobs'])),
                    cellText(_count(row['pending_events'])),
                    cellText(_count(row['retrying_events'])),
                    cellText(_count(row['dead_events'])),
                    cellText(_time(row['oldest_pending_at'])),
                  ],
              ],
            ),
          const MutedText(
            'Độ sâu = event chờ + event chờ thử lại. Nhiều event cùng cụm được '
            'gom (coalesce) thành một job; event hết lượt thử không tính vào độ sâu.',
            size: 12,
          ),
        ],
      ),
      const Gap(20),
      WebCard(
        title: 'Job tối ưu gần đây',
        children: [
          if (jobs.isEmpty)
            const MutedText('Chưa có job tối ưu nào.')
          else
            _table(
              width: 1000,
              columns: const [
                'Job',
                'Cụm',
                'Kích hoạt',
                'Version',
                'Event',
                'Request',
                'Thử',
                'Worker',
                'Xếp hàng',
                'Trạng thái',
              ],
              flex: const [4, 10, 8, 4, 4, 4, 3, 6, 5, 14],
              rows: [for (final job in jobs) _jobRow(job, clusterNames)],
            ),
        ],
      ),
      const Gap(20),
      WebCard(
        title: 'Các lần chạy gần đây',
        trailing: MutedText('Lượt vận hành, không gồm benchmark', size: 12),
        children: [
          if (runs.isEmpty)
            const MutedText('Chưa có lượt tối ưu vận hành nào.')
          else
            _table(
              width: 1000,
              columns: const [
                'Run',
                'Cụm',
                'Kích hoạt',
                'Thuật toán',
                'Trạng thái',
                'Version',
                'n_req',
                'solve_ms',
                'Thiếu kWh',
                'Lúc',
              ],
              flex: const [4, 10, 8, 7, 7, 4, 4, 5, 5, 4],
              rows: [for (final run in runs) _runRow(run)],
            ),
          const MutedText(
            'FEASIBLE: lịch hợp lệ nhưng chưa chứng minh tối ưu · FALLBACK: '
            'dùng LLF, kèm lý do AI trả · INFEASIBLE/ERROR: không phát lịch.',
            size: 12,
          ),
        ],
      ),
    ];
  }

  List<Widget> _jobRow(PortalRow job, Map<int?, String?> clusterNames) {
    final error = _map(job['error']);
    final cluster = _int(job['cluster_id']);
    return [
      cellText('#${job['job_id']}', bold: true),
      cellText(clusterNames[cluster] ?? 'Cụm #${cluster ?? '—'}'),
      cellText('${job['trigger_type'] ?? '—'}', size: 12),
      cellText(_version(job['version'])),
      cellText(_count(job['events_count'])),
      cellText(_count(job['request_count'])),
      cellText(_count(job['attempt_count'])),
      cellText('${job['worker_id'] ?? '—'}', size: 12),
      cellText(_time(job['queued_at'])),
      Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          solverStatusPill('${job['status'] ?? '—'}'),
          if (job['lease_expired'] == true)
            cellText(
              'lease hết hạn – worker có thể đã dừng',
              size: 11,
              color: AppColors.red,
            ),
          if (error.isNotEmpty)
            cellText(
              '${error['code'] ?? 'LỖI'}: ${error['message'] ?? ''}',
              size: 11,
              color: AppColors.red,
            ),
          if (job['retry_at'] != null)
            cellText('Thử lại lúc ${_time(job['retry_at'])}', size: 11),
        ],
      ),
    ];
  }

  List<Widget> _runRow(PortalRow run) {
    final shortfall = _map(run['kpi'])['total_shortfall_kwh'];
    final reason = run['fallback_reason']?.toString();
    return [
      cellText('#${run['run_id']}', bold: true),
      cellText('${run['cluster_name'] ?? 'Cụm #${run['cluster_id']}'}'),
      cellText('${run['trigger_type'] ?? '—'}', size: 12),
      cellText('${run['algorithm'] ?? '—'}', size: 12),
      Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          solverStatusPill('${run['status'] ?? '—'}'),
          if (reason != null)
            cellText(_fallbackReasons[reason] ?? reason, size: 11),
        ],
      ),
      cellText(_version(run['version'])),
      cellText(_count(run['n_requests'])),
      cellText(_duration(run['solve_ms'])),
      cellText(shortfall is num ? vnDec(shortfall, 1) : '—'),
      cellText(_time(run['started_at'])),
    ];
  }

  Widget _table({
    required double width,
    required List<String> columns,
    required List<int> flex,
    required List<List<Widget>> rows,
  }) => SingleChildScrollView(
    scrollDirection: Axis.horizontal,
    child: SizedBox(
      width: width,
      child: SimpleTable(columns: columns, flex: flex, rows: rows),
    ),
  );
}
