import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/screens/admin/admin_benchmark_screen.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:ev_sharegrid/widgets/common.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

http.Response _json(Object? data, [int status = 200]) => http.Response.bytes(
  utf8.encode(jsonEncode(data)),
  status,
  headers: {'content-type': 'application/json; charset=utf-8'},
);

const _scenariosPath = '/api/v1/admin/benchmark/scenarios';

/// Rows shaped like `GET /admin/benchmark/scenarios` (ticket 20 contract).
final _scenarios = [
  {
    'scenario_id': 1,
    'name': 'Balanced 500 request',
    'source_type': 'SIMULATED',
    'is_simulated': true,
    'seed': 42,
    'registry_users': 100000,
    'active_requests': 500,
    'runnable': false,
    'run_source': null,
    'ai_scenario_id': null,
    'result_count': 0,
    'last_measured_at': null,
    'created_at': '2026-12-01T08:00:00+07:00',
  },
  {
    'scenario_id': null,
    'name': "Kịch bản AI Engine 'demo'",
    'source_type': 'SIMULATED',
    'is_simulated': true,
    'seed': null,
    'registry_users': null,
    'active_requests': null,
    'runnable': true,
    'run_source': 'AI_SCENARIO',
    'ai_scenario_id': 'demo',
    'result_count': 0,
    'last_measured_at': null,
    'created_at': null,
  },
];

Map<String, dynamic> _historyRow({
  int id = 31,
  int scenarioId = 9,
  String algorithm = 'LLF',
  int repeat = 1,
}) => {
  'benchmark_id': id,
  'scenario_id': scenarioId,
  'scenario_name': "Kịch bản AI Engine 'demo'",
  'run_id': null,
  'algorithm': algorithm,
  'repeat_no': repeat,
  'code_version': 'abc123def456',
  'is_simulated': true,
  'measured_at': '2026-12-10T09:15:00+07:00',
  'metrics_json': {
    'status': 'FALLBACK',
    'algorithm': algorithm,
    'requested_algorithm': algorithm,
    'fallback_reason': 'NONE',
    'solve_ms': 12.3,
    'total_shortfall_kwh': 0.0,
    'total_cost_vnd': 5500.0,
    'peak_power_kw': 3.0,
    'on_time_rate': 1.0,
    'cap_violations': 0,
    'active_requests': 4,
    'seed': 42,
    'code_version': 'abc123def456',
    'source_type': 'SIMULATED',
    'is_simulated': true,
  },
};

Future<void> _open(
  WidgetTester tester,
  Future<http.Response> Function(http.Request) respond, {
  Future<http.Response> Function(http.Request)? other,
}) async {
  // Tall enough that the lazily built history card is on screen.
  tester.view.physicalSize = const Size(1440, 2400);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  final httpClient = MockClient((request) {
    if (other != null &&
        (request.method != 'GET' ||
            request.url.path != '/api/v1/admin/benchmark')) {
      return other(request);
    }
    if (request.url.path == _scenariosPath) {
      return Future.value(_json({'count': 0, 'data': []}));
    }
    expect(request.method, 'GET');
    expect(request.url.path, '/api/v1/admin/benchmark');
    return respond(request);
  });
  addTearDown(httpClient.close);
  await tester.pumpWidget(
    MaterialApp(
      home: AdminBenchmarkScreen(
        client: ApiClient(client: httpClient, baseUrl: 'http://localhost:8000'),
      ),
    ),
  );
}

void main() {
  late String reportJson;
  setUpAll(() {
    AppFonts.enabled = false;
    reportJson = File('ai_engine/benchmark_real.json').readAsStringSync();
  });

  testWidgets('renders report, cluster IDs and optional fields', (
    tester,
  ) async {
    final report = jsonDecode(reportJson) as Map<String, dynamic>;
    final milestones = report['milestones'] as List;
    final first =
        milestones.first['tariffs'][0]['algorithms'][0] as Map<String, dynamic>;
    first.remove('kpi');
    first.remove('fallback_reason');
    final cluster =
        milestones[1]['tariffs'][0]['algorithms'][0]['cluster_results']['1']
            as Map<String, dynamic>;
    // Older reports lack this field. Exercise the same UI with both versions.
    cluster['fallback_reason'] = 'THRESHOLD_EXCEEDED';

    await _open(
      tester,
      (_) async => _json({'source': 'benchmark_real.json', 'data': report}),
    );
    await tester.pumpAndSettle();

    expect(find.byType(SimpleTable), findsOneWidget);
    expect(find.text('Nguồn: file benchmark_real.json'), findsOneWidget);
    expect(find.text('Chưa có benchmark thật'), findsNothing);
    expect(find.text('Giá phẳng 2.700 đ/kWh (giả định)'), findsWidgets);
    expect(
      find.text('TOU EVN hạ áp 1.620 / 2.700 / 4.212 đ/kWh'),
      findsWidgets,
    );
    expect(find.text('MASTER_LP'), findsWidgets);
    expect(find.text('overnight_r050_s42\n249'), findsWidgets);
    expect(
      find.textContaining('LLF\nLLF cũ (trước EV-N04), 0a8d419'),
      findsWidgets,
    );
    expect(find.textContaining('THRESHOLD_EXCEEDED'), findsWidgets);
    expect(find.text('—'), findsWidgets);
    expect(tester.takeException(), isNull);
  });

  testWidgets('labels historical TOU as simulated', (tester) async {
    await _open(
      tester,
      (_) async => _json({
        'source': 'benchmark_result',
        'results': [
          {
            'scenario_id': 1,
            'algorithm': 'LLF',
            'metrics_json': {'tariff': 'evn_tou_1600_2400_4000_vnd_kwh'},
          },
        ],
      }),
    );
    await tester.pumpAndSettle();
    expect(
      find.text('TOU giả định 1.600 / 2.400 / 4.000 đ/kWh'),
      findsOneWidget,
    );
  });

  testWidgets('formats solve_ms as readable durations', (tester) async {
    await _open(
      tester,
      (_) async => _json({
        'source': 'benchmark_result',
        'results': [
          {
            'scenario_id': 1,
            'algorithm': 'LLF',
            'metrics_json': {'solve_ms': 12.3456},
          },
          {
            'scenario_id': 2,
            'algorithm': 'MILP_MPC',
            'metrics_json': {'solve_ms': 15234.5},
          },
        ],
      }),
    );
    await tester.pumpAndSettle();
    expect(find.text('12,3 ms'), findsOneWidget);
    expect(find.text('15,23 s'), findsOneWidget);
    expect(find.text('12.3456'), findsNothing);
  });

  testWidgets('hides prior results if reloading returns a malformed report', (
    tester,
  ) async {
    var calls = 0;
    await _open(tester, (_) async {
      if (++calls == 1) return _json(jsonDecode(reportJson));
      return _json({
        'source': 'benchmark_real.json',
        'data': {'milestones': {}},
      });
    });
    await tester.pumpAndSettle();
    expect(find.byType(SimpleTable), findsOneWidget);

    await tester.tap(find.text('Tải lại'));
    await tester.pumpAndSettle();
    expect(find.byType(SimpleTable), findsNothing);
    expect(
      find.textContaining('Báo cáo benchmark bị thiếu hoặc sai định dạng'),
      findsOneWidget,
    );
    expect(
      find.textContaining('milestones phải là một danh sách JSON'),
      findsOneWidget,
    );
  });

  testWidgets('shows connection errors and can retry the benchmark API', (
    tester,
  ) async {
    var calls = 0;
    await _open(tester, (_) async {
      if (++calls == 1) throw http.ClientException('Connection refused');
      return _json({'source': 'benchmark_result', 'count': 0, 'results': []});
    });
    await tester.pumpAndSettle();
    expect(
      find.textContaining('Không kết nối được máy chủ benchmark'),
      findsOneWidget,
    );
    expect(find.byType(SimpleTable), findsNothing);

    await tester.tap(find.text('Thử tải lại'));
    await tester.pumpAndSettle();
    expect(calls, 2);
    expect(
      find.textContaining('Chưa có dữ liệu benchmark thật'),
      findsOneWidget,
    );
    expect(find.byType(SimpleTable), findsNothing);
  });

  testWidgets('reports a missing benchmark data source', (tester) async {
    await _open(tester, (_) async => _json({'detail': 'not found'}, 404));
    await tester.pumpAndSettle();
    expect(
      find.text('Máy chủ không cung cấp dữ liệu benchmark (HTTP 404).'),
      findsOneWidget,
    );
    expect(find.byType(SimpleTable), findsNothing);
  });

  testWidgets('ends the loading state when the benchmark API times out', (
    tester,
  ) async {
    final response = Completer<http.Response>();
    await _open(tester, (_) => response.future);
    expect(find.byType(LinearProgressIndicator), findsOneWidget);
    await tester.pump(const Duration(seconds: 10));
    await tester.pumpAndSettle();
    expect(find.textContaining('không phản hồi trong 10 giây'), findsOneWidget);
    expect(find.byType(LinearProgressIndicator), findsNothing);
    expect(find.byType(SimpleTable), findsNothing);
    response.complete(_json({}));
    await tester.pump();
  });

  testWidgets(
    'runs the chosen scenario and shows its saved history from the DB',
    (tester) async {
      final posts = <Map<String, dynamic>>[];
      final historyQueries = <Map<String, String>>[];
      var saved = <Map<String, dynamic>>[];
      await _open(
        tester,
        (request) async {
          historyQueries.add(request.url.queryParameters);
          return _json({
            'source': 'benchmark_result',
            'count': saved.length,
            'results': saved,
          });
        },
        other: (request) async {
          if (request.url.path == _scenariosPath) {
            return _json({'count': _scenarios.length, 'data': _scenarios});
          }
          expect(request.method, 'POST');
          expect(request.url.path, '/api/v1/admin/benchmark/run');
          posts.add(jsonDecode(request.body) as Map<String, dynamic>);
          saved = [
            _historyRow(id: 31, algorithm: 'MILP_MPC'),
            _historyRow(id: 32, algorithm: 'LLF'),
          ];
          return _json({
            'scenario_id': 9,
            'scenario_name': "Kịch bản AI Engine 'demo'",
            'scenario_created': true,
            'code_version': 'abc123def456',
            'is_simulated': true,
            'seed': 42,
            'repeats': 1,
            'not_implemented': [],
            'summary': [],
            'results': saved,
          });
        },
      );
      await tester.pumpAndSettle();

      await tester.tap(find.text("Kịch bản AI Engine 'demo'"));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Chạy benchmark'));
      await tester.pumpAndSettle();

      expect(posts, [
        {
          'scenario_id': 'demo',
          'algorithms': ['MILP_MPC', 'LLF'],
          'repeats': 1,
        },
      ]);
      expect(historyQueries.last, {'scenario_id': '9'});
      expect(find.text('Nguồn: DB (bảng benchmark_result)'), findsOneWidget);
      expect(find.text('Kết quả đo · 2 lượt · kịch bản 9'), findsOneWidget);
      expect(
        find.text('Mô phỏng · abc123def456\n10/12/2026 09:15'),
        findsNWidgets(2),
      );
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('lists a descriptive-only scenario but does not run it', (
    tester,
  ) async {
    final historyQueries = <Map<String, String>>[];
    var posts = 0;
    await _open(
      tester,
      (request) async {
        historyQueries.add(request.url.queryParameters);
        return _json({'source': 'benchmark_result', 'count': 0, 'results': []});
      },
      other: (request) async {
        if (request.url.path == _scenariosPath) {
          return _json({'count': _scenarios.length, 'data': _scenarios});
        }
        posts++;
        return _json({}, 500);
      },
    );
    await tester.pumpAndSettle();

    expect(find.text('Balanced 500 request'), findsOneWidget);
    expect(
      find.text('Mô phỏng · Mã 1 · 500 request · seed 42 · 0 lượt đã lưu'),
      findsOneWidget,
    );
    expect(find.text('Chỉ có mô tả · không chạy được'), findsOneWidget);

    await tester.tap(find.text('Balanced 500 request'));
    await tester.pumpAndSettle();
    expect(historyQueries.last, {'scenario_id': '1'});
    expect(
      find.textContaining('chỉ có mô tả (chưa có dữ liệu đầu vào'),
      findsOneWidget,
    );

    await tester.tap(find.text('Chạy benchmark'));
    await tester.pumpAndSettle();
    expect(posts, 0);
  });

  testWidgets('sends the page 20 snapshot and shows the backend message', (
    tester,
  ) async {
    final posts = <Map<String, dynamic>>[];
    await _open(
      tester,
      (_) async =>
          _json({'source': 'benchmark_result', 'count': 0, 'results': []}),
      other: (request) async {
        if (request.url.path == _scenariosPath) {
          return _json({'count': _scenarios.length, 'data': _scenarios});
        }
        posts.add(jsonDecode(request.body) as Map<String, dynamic>);
        return _json({
          'detail': {
            'code': 'BENCHMARK_NO_RESULTS',
            'message': 'AI Engine không chạy được thuật toán nào đã chọn.',
            'details': {
              'not_implemented': ['EDF'],
            },
            'suggestions': [],
          },
        }, 409);
      },
    );
    await tester.pumpAndSettle();

    await tester.tap(find.text('Ca kiểm chuẩn Trang 20 (snapshot gửi kèm)'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('LLF'));
    await tester.tap(find.text('EDF'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Chạy benchmark'));
    await tester.pumpAndSettle();

    expect(posts, hasLength(1));
    expect(posts.single['scenario_id'], 'page20');
    expect(posts.single['algorithms'], ['MILP_MPC', 'EDF']);
    expect(posts.single['repeats'], 1);
    expect((posts.single['snapshot'] as Map)['input_version'], 'page20-v1');
    expect(
      find.text('AI Engine không chạy được thuật toán nào đã chọn. (HTTP 409)'),
      findsOneWidget,
    );
  });

  testWidgets('shows only the algorithms the AI Engine reports', (
    tester,
  ) async {
    await _open(
      tester,
      (_) async =>
          _json({'source': 'benchmark_result', 'count': 0, 'results': []}),
      other: (request) async => _json({
        'count': _scenarios.length,
        'data': _scenarios,
        'algorithms': ['MILP_MPC', 'LLF', 'EDF', 'NSGA_II'],
        'algorithms_source': 'AI_ENGINE',
      }),
    );
    await tester.pumpAndSettle();

    for (final name in ['MILP_MPC', 'LLF', 'EDF']) {
      expect(find.text(name), findsOneWidget);
    }
    for (final name in ['NSGA_II', 'CP_SAT', 'MILP', 'LP_MPC', 'ASAP']) {
      expect(find.text(name), findsNothing);
    }
    expect(find.textContaining('Chưa đọc được danh sách'), findsNothing);
  });

  testWidgets('runs a large seeded scenario one algorithm at a time', (
    tester,
  ) async {
    final posts = <Map<String, dynamic>>[];
    final scenario = {
      ..._scenarios.first,
      'name': 'Kịch bản Test 100 requests',
      'active_requests': 100,
      'runnable': true,
      'run_source': 'SCENARIO_FILE',
    };
    await _open(
      tester,
      (_) async =>
          _json({'source': 'benchmark_result', 'count': 0, 'results': []}),
      other: (request) async {
        if (request.url.path == _scenariosPath) {
          return _json({
            'count': 1,
            'data': [scenario],
            'algorithms': benchmarkAlgorithms,
            'algorithms_source': 'AI_ENGINE',
          });
        }
        final body = jsonDecode(request.body) as Map<String, dynamic>;
        posts.add(body);
        final algorithm = (body['algorithms'] as List).single as String;
        return _json({
          'scenario_id': 1,
          'scenario_name': 'Kịch bản Test 100 requests',
          'code_version': 'abc123def456',
          'is_simulated': true,
          'seed': 42,
          'repeats': 1,
          'not_implemented': [],
          'summary': [
            {
              'algorithm': algorithm,
              'status': 'FEASIBLE',
              'actual_algorithms': [algorithm],
              'kpi': {'total_cost_vnd': 1000},
              'solve_ms_mean': 12.0,
            },
          ],
          'results': [_historyRow(algorithm: algorithm)],
        });
      },
    );
    await tester.pumpAndSettle();

    await tester.tap(find.text('Kịch bản Test 100 requests'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Chạy benchmark'));
    await tester.pumpAndSettle();

    expect(
      [for (final post in posts) post['algorithms']],
      [
        ['MILP_MPC'],
        ['LLF'],
      ],
    );
    expect(find.textContaining('MILP_MPC · FEASIBLE'), findsOneWidget);
    expect(find.textContaining('LLF · FEASIBLE'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
