import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../data/api.dart';
import '../../data/benchmark.dart';
import '../../data/charging_time.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/portal_data.dart';
import '../../widgets/web_shell.dart';
import 'admin_common.dart';

/// Algorithms accepted by `POST /admin/benchmark/run` (`ai_engine.schemas`).
const benchmarkAlgorithms = [
  'MILP_MPC',
  'LP_MPC',
  'MASTER_LP',
  'LLF',
  'FCFS',
  'EDF',
  'EQUAL_SHARE',
  'ASAP',
];

/// The hand-checked example (report §16.5), sent as a snapshot labelled
/// `page20` until the backend has registered it as a scenario.
const _page20Key = 'page20';
const _page20Asset = 'ai_engine/samples/page20_input.json';

/// A5 – Benchmark Lab: chọn kịch bản + thuật toán, chạy, xem lịch sử đo.
class AdminBenchmarkScreen extends StatefulWidget {
  const AdminBenchmarkScreen({super.key, this.client});

  final ApiClient? client;

  @override
  State<AdminBenchmarkScreen> createState() => _AdminBenchmarkScreenState();
}

class _AdminBenchmarkScreenState extends State<AdminBenchmarkScreen> {
  ApiClient get _api => widget.client ?? apiClient;

  // History table.
  bool _loading = false;
  String? _error;
  String? _source;
  List<BenchmarkPoint> _points = const [];
  int? _historyScenarioId;
  int _historyToken = 0;

  // Scenario and algorithm picker.
  List<BenchmarkScenario> _scenarios = const [];
  List<String> _available = benchmarkAlgorithms;
  bool _algorithmsFromAi = false;
  String? _scenarioError;
  String? _selectedKey;
  final Set<String> _algorithms = {'MILP_MPC', 'LLF'};
  int _repeats = 1;

  // Latest run.
  bool _running = false;
  String? _progress;
  Map<String, dynamic>? _latestRun;
  String? _runError;
  int? _runMs;

  @override
  void initState() {
    super.initState();
    _loadScenarios();
    _load();
  }

  static String _key(BenchmarkScenario scenario) => scenario.id != null
      ? 'id:${scenario.id}'
      : 'ai:${scenario.aiScenarioId ?? scenario.name}';

  /// The page 20 snapshot is offered until a run has registered it.
  bool get _offerPage20 =>
      !_scenarios.any((s) => s.name.startsWith("Snapshot '$_page20Key'"));

  BenchmarkScenario? get _selected {
    for (final scenario in _scenarios) {
      if (_key(scenario) == _selectedKey) return scenario;
    }
    return null;
  }

  bool get _page20Selected => _selectedKey == _page20Key && _offerPage20;

  bool get _canRun =>
      !_running &&
      _algorithms.isNotEmpty &&
      (_page20Selected || (_selected?.runnable ?? false));

  Future<void> _loadScenarios() async {
    setState(() => _scenarioError = null);
    try {
      final body = await _api.getBenchmarkScenarios();
      final scenarios = [
        for (final row in portalRows(body['data'])) BenchmarkScenario(row),
      ];
      final reported = [
        for (final name in (body['algorithms'] as List?) ?? const [])
          if (benchmarkAlgorithms.contains(name)) name as String,
      ];
      if (!mounted) return;
      setState(() {
        _scenarios = scenarios;
        if (reported.isNotEmpty) {
          _available = [
            for (final name in benchmarkAlgorithms)
              if (reported.contains(name)) name,
          ];
          _algorithms.retainWhere(_available.contains);
        }
        _algorithmsFromAi = body['algorithms_source'] == 'AI_ENGINE';
      });
    } catch (error) {
      if (!mounted) return;
      setState(
        () => _scenarioError = switch (error) {
          ApiException() => error.userMessage,
          TimeoutException() =>
            'Máy chủ không trả danh sách kịch bản trong 10 giây.',
          _ => 'Không tải được danh sách kịch bản benchmark.',
        },
      );
    }
  }

  Future<void> _load() async {
    final token = ++_historyToken;
    final scenarioId = _historyScenarioId;
    setState(() {
      _loading = true;
      _error = null;
      _source = null;
      _points = const [];
    });
    try {
      final response = await _api.getBenchmark(scenarioId: scenarioId);
      final points = BenchmarkPoint.parse(response);
      if (!mounted || token != _historyToken) return;
      setState(() {
        _source = response['source']?.toString();
        _points = points;
      });
    } catch (error) {
      if (!mounted || token != _historyToken) return;
      setState(() => _error = _describeError(error));
    } finally {
      if (mounted && token == _historyToken) setState(() => _loading = false);
    }
  }

  void _select(String key, {int? historyScenarioId}) {
    setState(() {
      _selectedKey = key;
      _historyScenarioId = historyScenarioId;
    });
    _load();
  }

  void _showAllHistory() {
    setState(() => _historyScenarioId = null);
    _load();
  }

  Future<void> _run() async {
    if (!_canRun) return;
    final selected = _selected;
    final algorithms = [
      for (final name in _available)
        if (_algorithms.contains(name)) name,
    ];
    final watch = Stopwatch()..start();
    setState(() {
      _running = true;
      _latestRun = null;
      _runError = null;
    });
    try {
      final Map<String, dynamic> result;
      if (_page20Selected) {
        final json = await rootBundle.loadString(_page20Asset);
        result = await _api.runBenchmark(
          scenarioId: _page20Key,
          algorithms: algorithms,
          repeats: _repeats,
          snapshot: jsonDecode(json) as Map<String, dynamic>,
        );
      } else if (selected!.runsPerAlgorithm) {
        final summary = <Object?>[];
        final saved = <Object?>[];
        Map<String, dynamic> last = const {};
        for (var i = 0; i < algorithms.length; i++) {
          if (mounted) {
            setState(
              () => _progress =
                  'Đang chạy ${algorithms[i]} (${i + 1}/${algorithms.length}) · '
                  '${vnInt(selected.activeRequests ?? 0)} request',
            );
          }
          last = await _api.runBenchmark(
            scenarioId: selected.runKey!,
            algorithms: [algorithms[i]],
            repeats: _repeats,
          );
          summary.addAll((last['summary'] as List?) ?? const []);
          saved.addAll((last['results'] as List?) ?? const []);
        }
        result = {...last, 'summary': summary, 'results': saved};
      } else {
        result = await _api.runBenchmark(
          scenarioId: selected.runKey!,
          algorithms: algorithms,
          repeats: _repeats,
        );
      }
      if (!mounted) return;
      final scenarioId = result['scenario_id'];
      setState(() {
        _latestRun = result;
        _runMs = watch.elapsedMilliseconds;
        if (scenarioId is int) {
          _historyScenarioId = scenarioId;
          _selectedKey = 'id:$scenarioId';
        }
      });
      await Future.wait([_loadScenarios(), _load()]);
      // An unregistered scenario keeps its key until the list shows its id.
      if (mounted && _selected == null && selected != null) {
        setState(() => _selectedKey = _key(selected));
      }
    } catch (error) {
      if (mounted) {
        setState(
          () => _runError = switch (error) {
            TimeoutException() => 'Máy chủ chưa trả kết quả sau 125 giây.',
            ApiException() => error.userMessage,
            _ => 'Không thể chạy benchmark cho kịch bản đã chọn.',
          },
        );
      }
    } finally {
      if (mounted) {
        setState(() {
          _running = false;
          _progress = null;
        });
      }
    }
  }

  String _describeError(Object error) => switch (error) {
    FormatException(:final message) =>
      'Báo cáo benchmark bị thiếu hoặc sai định dạng. $message',
    TimeoutException() =>
      'Máy chủ benchmark không phản hồi trong 10 giây. Hãy thử tải lại.',
    ApiException(statusCode: 401) =>
      'Hãy đăng nhập bằng tài khoản quản trị để xem benchmark (HTTP 401).',
    ApiException(statusCode: 403) =>
      'Tài khoản hiện tại không có quyền xem benchmark (HTTP 403).',
    ApiException(statusCode: 404) =>
      'Máy chủ không cung cấp dữ liệu benchmark (HTTP 404).',
    ApiException(:final statusCode, :final message) =>
      'Máy chủ không tải được benchmark (HTTP $statusCode). $message',
    _ =>
      'Không kết nối được máy chủ benchmark. Kiểm tra backend và địa chỉ API, rồi thử tải lại.',
  };

  String _number(double? value) => value?.toString() ?? '—';
  String _integer(int? value) => value?.toString() ?? '—';

  /// Solver wall time: milliseconds below one second, seconds above.
  static String _duration(num? ms) => switch (ms) {
    null => '—',
    >= 1000 => '${vnDec(ms / 1000, 2)} s',
    _ => '${vnDec(ms, 1)} ms',
  };

  static String _measuredAt(DateTime instant) =>
      '${formatChargingDate(vietnamWallTime(instant))} '
      '${formatVietnamTime(instant)}';

  /// Reads the prices encoded in a report's tariff key, e.g.
  /// `evn_tou_1620_2700_4212_vnd_kwh`, so no price is hard-coded here.
  String _tariff(String? value) {
    if (value == null) return '—';
    // Báo cáo EV-N07 ghi mã biểu giá ngắn; giá phẳng là giả định (A01-1/4).
    if (value == 'TOU') return 'TOU EVN hạ áp 1.620 / 2.700 / 4.212 đ/kWh';
    if (value == 'FLAT') return 'Giá phẳng 2.700 đ/kWh (giả định)';
    final prices = RegExp(
      r'\d+',
    ).allMatches(value).map((match) => vnInt(int.parse(match[0]!))).join(' / ');
    if (prices.isEmpty) return value;
    final kind = value.startsWith('fixed_')
        ? 'Cố định'
        : value == 'evn_tou_1620_2700_4212_vnd_kwh'
        ? 'TOU EVN hạ áp'
        : 'TOU giả định';
    return '$kind $prices đ/kWh';
  }

  String _status(BenchmarkMetrics metrics) =>
      [metrics.status ?? '—', ?metrics.fallbackReason].join('\n');

  String get _sourceLabel => switch (_source) {
    'benchmark_result' => 'Nguồn: DB (bảng benchmark_result)',
    'benchmark_real.json' => 'Nguồn: file benchmark_real.json',
    final other => 'Nguồn: $other',
  };

  /// "Mô phỏng · code_version" and, for stored rows, the measuring time.
  String _provenance(BenchmarkPoint point) => [
    '${point.isSimulated ? 'Mô phỏng' : 'Đo thật'} · '
        '${point.codeVersion ?? 'code_version chưa ghi'}',
    if (point.measuredAt case final at?) _measuredAt(at),
  ].join('\n');

  Widget _actual(BenchmarkPoint point) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      cellText(
        point.actualAlgorithms.isEmpty
            ? '—'
            : point.actualAlgorithms.join(' + '),
      ),
      for (final cluster in point.clusters)
        cellText(
          'Cụm ${cluster.id} · ${cluster.actualAlgorithm ?? '—'} · '
          '${_status(cluster.metrics).replaceAll('\n', ' · ')}',
          size: 11,
        ),
    ],
  );

  Widget _scenarioTile({
    required String key,
    required String title,
    required String details,
    required bool runnable,
    int? historyScenarioId,
  }) {
    final selected = key == _selectedKey;
    return InkWell(
      borderRadius: BorderRadius.circular(14),
      onTap: _running
          ? null
          : () => _select(key, historyScenarioId: historyScenarioId),
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 4),
        child: Row(
          children: [
            Icon(
              selected
                  ? Icons.radio_button_checked_rounded
                  : Icons.radio_button_unchecked_rounded,
              size: 20,
              color: runnable ? AppColors.blue : AppColors.muted,
            ),
            const Gap(10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  BoldText(
                    title,
                    size: 14,
                    color: runnable ? AppColors.ink : AppColors.muted,
                  ),
                  MutedText(details, size: 12),
                ],
              ),
            ),
            const Gap(8),
            runnable
                ? Pill.sky('Chạy được')
                : Pill.neutral('Chỉ có mô tả · không chạy được'),
          ],
        ),
      ),
    );
  }

  String _scenarioDetails(BenchmarkScenario scenario) => [
    scenario.isSimulated ? 'Mô phỏng' : 'Dữ liệu thật',
    if (scenario.id != null) 'Mã ${scenario.id}' else 'Chưa đăng ký trong DB',
    if (scenario.activeRequests case final n?) '${vnInt(n)} request',
    if (scenario.seed case final seed?) 'seed $seed',
    '${scenario.resultCount} lượt đã lưu',
  ].join(' · ');

  Widget _scenarioCard() => WebCard(
    title: 'Kịch bản',
    children: [
      if (_scenarioError != null) InfoNote(_scenarioError!, warn: true),
      for (final scenario in _scenarios)
        _scenarioTile(
          key: _key(scenario),
          title: scenario.name,
          details: _scenarioDetails(scenario),
          runnable: scenario.runnable,
          historyScenarioId: scenario.id,
        ),
      if (_offerPage20)
        _scenarioTile(
          key: _page20Key,
          title: 'Ca kiểm chuẩn Trang 20 (snapshot gửi kèm)',
          details:
              'Mô phỏng · 4 request, báo cáo mục 16.5 · '
              'đăng ký vào DB sau lần chạy đầu tiên',
          runnable: true,
        ),
      if (_selected case final scenario? when !scenario.runnable)
        const InfoNote(
          'Kịch bản này chỉ có mô tả (chưa có dữ liệu đầu vào cho AI Engine) nên không chạy được. Chọn kịch bản có nhãn "Chạy được".',
          warn: true,
        ),
    ],
  );

  Widget _algorithmCard() => WebCard(
    title: 'Thuật toán',
    children: [
      Wrap(
        spacing: 8,
        runSpacing: 8,
        children: [
          for (final name in _available)
            FilterChipX(
              name,
              selected: _algorithms.contains(name),
              onTap: _running
                  ? null
                  : () => setState(
                      () => _algorithms.contains(name)
                          ? _algorithms.remove(name)
                          : _algorithms.add(name),
                    ),
            ),
        ],
      ),
      Row(
        children: [
          const MutedText('Số lần lặp', size: 13),
          const Gap(10),
          DropdownButton<int>(
            value: _repeats,
            items: [
              for (var n = 1; n <= 5; n++)
                DropdownMenuItem(value: n, child: Text('$n')),
            ],
            onChanged: _running
                ? null
                : (value) => setState(() => _repeats = value ?? 1),
          ),
        ],
      ),
      if (!_algorithmsFromAi && _scenarios.isNotEmpty)
        const InfoNote(
          'Chưa đọc được danh sách thuật toán từ AI Engine; đang hiện các thuật toán theo hợp đồng API.',
          warn: true,
        ),
      if (_selected case final scenario? when scenario.runsPerAlgorithm)
        const InfoNote(
          'Kịch bản lớn chạy lần lượt từng thuật toán, mỗi cụm một lượt giải; có thể mất vài phút.',
        ),
      if (_algorithms.isEmpty)
        const InfoNote('Chọn ít nhất một thuật toán.', warn: true),
      Align(
        alignment: Alignment.centerLeft,
        child: WebBtn(
          _running ? 'Đang chạy benchmark…' : 'Chạy benchmark',
          primary: true,
          icon: Icons.play_arrow_rounded,
          onTap: _canRun ? _run : null,
        ),
      ),
    ],
  );

  Widget _latestRunCard(Map<String, dynamic> run) {
    final notImplemented = (run['not_implemented'] as List?) ?? const [];
    return WebCard(
      title: 'Lượt chạy vừa lưu · ${run['scenario_name'] ?? '—'}',
      trailing: Pill.warning(
        run['is_simulated'] == false ? 'Đo thật' : 'Mô phỏng',
      ),
      children: [
        MutedText(
          'code_version ${run['code_version'] ?? '—'} · seed ${run['seed'] ?? '—'} · '
          '${run['repeats'] ?? '—'} lần lặp · chờ API ${_duration(_runMs)} '
          '(gồm mạng, khác solve_ms)',
          size: 12,
        ),
        if (notImplemented.isNotEmpty)
          InfoNote(
            'AI Engine chưa hỗ trợ: ${notImplemented.join(', ')} (không lưu).',
            warn: true,
          ),
        for (final item in portalRows(run['summary']))
          ListTile(
            contentPadding: EdgeInsets.zero,
            title: BoldText('${item['algorithm']} · ${item['status']}'),
            subtitle: MutedText(
              'Thực chạy ${(item['actual_algorithms'] as List?)?.join(', ') ?? '—'} · '
              'solve_ms TB ${_duration(item['solve_ms_mean'] as num?)}',
            ),
            trailing: MutedText(switch ((item['kpi']
                as Map?)?['total_cost_vnd']) {
              final num cost => '${vnInt(cost.round())} đ',
              _ => '—',
            }),
          ),
      ],
    );
  }

  String get _historyTitle {
    final id = _historyScenarioId;
    if (id == null) return 'Kết quả đo · ${_points.length} lượt';
    return 'Kết quả đo · ${_points.length} lượt · kịch bản $id';
  }

  @override
  Widget build(BuildContext context) => WebShell(
    portal: Portal.admin,
    route: '/admin/benchmark',
    eyebrow: 'Quản trị · số đo từ máy chủ',
    title: 'Benchmark thuật toán',
    simulationLabel: 'Kịch bản mô phỏng',
    actions: [
      if (_source != null) Pill.neutral(_sourceLabel),
      WebBtn(
        _loading ? 'Đang tải…' : 'Tải lại',
        primary: true,
        icon: Icons.refresh_rounded,
        onTap: _loading ? null : _load,
      ),
    ],
    children: [
      _scenarioCard(),
      _algorithmCard(),
      if (_running) const LinearProgressIndicator(),
      if (_progress case final progress?) MutedText(progress, size: 13),
      if (_runError != null) InfoNote(_runError!, warn: true),
      if (_latestRun case final run?) _latestRunCard(run),
      if (_loading) const LinearProgressIndicator(minHeight: 3),
      if (_error != null)
        WebCard(
          children: [
            InfoNote(_error!, warn: true),
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton.icon(
                onPressed: _loading ? null : _load,
                icon: const Icon(Icons.refresh_rounded),
                label: const Text('Thử tải lại'),
              ),
            ),
          ],
        ),
      if (!_loading && _error == null && _points.isEmpty)
        const WebCard(
          children: [
            InfoNote(
              'Chưa có dữ liệu benchmark thật. Máy chủ chưa cung cấp báo cáo có kết quả.',
              warn: true,
            ),
          ],
        ),
      if (_source == 'benchmark_real.json' && _points.isNotEmpty)
        const InfoNote(
          'Bảng benchmark_result còn rỗng: đang hiển thị báo cáo đo sẵn từ file benchmark_real.json. Chạy một kịch bản để lưu kết quả vào DB.',
          warn: true,
        ),
      if (_points.isNotEmpty)
        WebCard(
          title: _historyTitle,
          trailing: _historyScenarioId == null
              ? null
              : TextButton(
                  onPressed: _loading ? null : _showAllHistory,
                  child: const Text('Xem mọi kịch bản'),
                ),
          children: [
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: SizedBox(
                width: 1710,
                child: SimpleTable(
                  columns: const [
                    'Kịch bản / request',
                    'Biểu giá',
                    'Thuật toán yêu cầu',
                    'Thuật toán thực chạy',
                    'Đúng hạn',
                    'Thiếu kWh',
                    'Chi phí VND',
                    'Đỉnh kW',
                    'Vượt trần',
                    'solve_ms',
                    'Trạng thái / lý do',
                    'Nhãn · code_version',
                  ],
                  flex: const [10, 13, 10, 18, 7, 8, 10, 6, 5, 9, 10, 12],
                  rows: [
                    for (final point in _points)
                      [
                        cellText(
                          [
                            ?point.scenarioName,
                            point.llfThroughput
                                ? '${point.milestone}\nbài test thông lượng LLF'
                                : point.milestone,
                          ].join('\n'),
                        ),
                        cellText(_tariff(point.tariff)),
                        cellText(
                          point.variant == null || point.variant == 'DEFAULT'
                              ? point.requestedAlgorithm
                              : '${point.requestedAlgorithm}\n${point.variant}',
                          bold: true,
                        ),
                        _actual(point),
                        cellText(
                          point.metrics.onTimeRate == null
                              ? '—'
                              : '${(point.metrics.onTimeRate! * 100).toStringAsFixed(2)}%',
                        ),
                        cellText(_number(point.metrics.shortfallKwh)),
                        cellText(_number(point.metrics.costVnd)),
                        cellText(_number(point.metrics.peakKw)),
                        cellText(_integer(point.metrics.capViolations)),
                        cellText(_duration(point.metrics.solveMs)),
                        cellText(_status(point.metrics)),
                        cellText(_provenance(point), size: 12),
                      ],
                  ],
                ),
              ),
            ),
          ],
        ),
    ],
  );
}
