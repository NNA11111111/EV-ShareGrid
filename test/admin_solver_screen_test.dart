import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/screens/admin/admin_solver_screen.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

http.Response _json(Object? data, [int status = 200]) => http.Response.bytes(
  utf8.encode(jsonEncode(data)),
  status,
  headers: {'content-type': 'application/json; charset=utf-8'},
);

const _jobs = {
  'as_of': '2026-12-10T18:05:00+07:00',
  'queue': [
    {
      'cluster_id': 1,
      'cluster_name': 'Hải Châu – Trung tâm',
      'cluster_status': 'ACTIVE',
      'queued_jobs': 1,
      'running_jobs': 1,
      'failed_jobs': 1,
      'pending_events': 5,
      'retrying_events': 2,
      'dead_events': 3,
      'oldest_pending_at': '2026-12-10T18:01:00+07:00',
      'queue_depth': 7,
    },
    {
      'cluster_id': 2,
      'cluster_name': 'Sơn Trà – Ven biển',
      'cluster_status': 'ACTIVE',
      'queued_jobs': 0,
      'running_jobs': 0,
      'failed_jobs': 0,
      'pending_events': 0,
      'retrying_events': 0,
      'dead_events': 0,
      'oldest_pending_at': null,
      'queue_depth': 0,
    },
  ],
  'totals': {
    'queued_jobs': 1,
    'running_jobs': 1,
    'failed_jobs': 1,
    'pending_events': 5,
    'retrying_events': 2,
    'dead_events': 3,
    'queue_depth': 7,
  },
  'count': 2,
  'jobs': [
    {
      'job_id': 13,
      'cluster_id': 1,
      'status': 'RUNNING',
      'trigger_type': 'PORT_FAULT',
      'version': 8,
      'attempt_count': 1,
      'events_count': 4,
      'request_count': 3,
      'worker_id': 'worker-2',
      'lease_expires_at': '2026-12-10T18:06:00+07:00',
      'lease_expired': true,
      'error': null,
      'retry_at': null,
      'superseded_by_job_id': null,
      'queued_at': '2026-12-10T18:04:00+07:00',
      'started_at': '2026-12-10T18:04:01+07:00',
      'finished_at': null,
      'wait_ms': 1000,
      'run_ms': null,
    },
    {
      'job_id': 12,
      'cluster_id': 1,
      'status': 'FAILED',
      'trigger_type': 'NEW_BOOKING',
      'version': 7,
      'attempt_count': 2,
      'events_count': 6,
      'request_count': 2,
      'worker_id': 'worker-1',
      'lease_expires_at': null,
      'lease_expired': null,
      'error': {
        'code': 'AI_UNAVAILABLE',
        'message': 'AI Engine không phản hồi',
      },
      'retry_at': '2026-12-10T18:10:00+07:00',
      'superseded_by_job_id': null,
      'queued_at': '2026-12-10T18:00:00+07:00',
      'started_at': '2026-12-10T18:00:01+07:00',
      'finished_at': '2026-12-10T18:00:02+07:00',
      'wait_ms': 780,
      'run_ms': 500,
    },
  ],
};

const _runs = {
  'as_of': '2026-12-10T18:05:00+07:00',
  'count': 2,
  'runs': [
    {
      'run_id': 5,
      'job_id': 12,
      'cluster_id': 1,
      'cluster_name': 'Hải Châu – Trung tâm',
      'version': 7,
      'algorithm': 'LLF',
      'status': 'FALLBACK',
      'fallback': true,
      'fallback_reason': 'TIME_BUDGET_EXHAUSTED',
      'trigger_type': 'NEW_BOOKING',
      'solve_ms': 1340,
      'n_requests': 412,
      'kpi': {'total_shortfall_kwh': 3.4},
      'started_at': '2026-12-10T17:45:00+07:00',
    },
    {
      'run_id': 4,
      'job_id': 11,
      'cluster_id': 2,
      'cluster_name': 'Sơn Trà – Ven biển',
      'version': 3,
      'algorithm': 'MILP_MPC',
      'status': 'OPTIMAL',
      'fallback': false,
      'trigger_type': 'PERIODIC',
      'solve_ms': 120,
      'n_requests': 38,
      'kpi': {'total_shortfall_kwh': 0},
      'started_at': '2026-12-10T17:30:00+07:00',
    },
  ],
  'summary': {
    'total_runs': 9,
    'fallback_count': 4,
    'avg_solve_ms': 730.0,
    'max_solve_ms': 1340,
    'by_status': {'FALLBACK': 4, 'OPTIMAL': 5},
  },
};

Future<List<String>> _open(
  WidgetTester tester,
  Future<http.Response> Function(http.Request) respond,
) async {
  tester.view.physicalSize = const Size(1440, 1400);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  final paths = <String>[];
  final httpClient = MockClient((request) {
    expect(request.method, 'GET');
    paths.add(request.url.path);
    return respond(request);
  });
  addTearDown(httpClient.close);
  await tester.pumpWidget(
    MaterialApp(
      home: AdminSolverScreen(
        client: ApiClient(client: httpClient, baseUrl: 'http://localhost:8000'),
      ),
    ),
  );
  await tester.pumpAndSettle();
  return paths;
}

Future<http.Response> _fixture(http.Request request) async =>
    switch (request.url.path) {
      '/api/v1/admin/jobs' => _json(_jobs),
      '/api/v1/admin/runs' => _json(_runs),
      _ => _json({'detail': 'not found'}, 404),
    };

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('hiển thị hàng đợi, job và run từ /admin/jobs và /admin/runs', (
    tester,
  ) async {
    final paths = await _open(tester, _fixture);

    expect(paths, containsAll(['/api/v1/admin/jobs', '/api/v1/admin/runs']));
    // Không còn nhãn mô phỏng hay số cứng cũ.
    expect(find.text('Dữ liệu mô phỏng'), findsNothing);
    expect(find.text('J-2297'), findsNothing);
    expect(find.text('1.840 ms'), findsNothing);

    // KPI tổng từ totals và summary.
    expect(find.text('Độ sâu hàng đợi'), findsOneWidget);
    expect(find.text('7'), findsWidgets);
    expect(find.textContaining('5 chờ · 2 thử lại'), findsOneWidget);
    expect(
      find.textContaining('2 thử lại · 3 event hết lượt thử'),
      findsOneWidget,
    );
    expect(find.text('4 / 9'), findsOneWidget);
    expect(find.text('730 ms'), findsOneWidget);
    expect(find.textContaining('Cao nhất 1,34 s'), findsOneWidget);

    // Hàng đợi theo cụm.
    expect(find.text('Hải Châu – Trung tâm'), findsWidgets);
    expect(find.text('Sơn Trà – Ven biển'), findsWidgets);
    expect(find.textContaining('10/12 18:01'), findsNWidgets(2));

    // Job: trạng thái, worker, lỗi, lease hết hạn.
    expect(find.text('#13'), findsOneWidget);
    expect(find.text('worker-2'), findsOneWidget);
    expect(find.textContaining('lease hết hạn'), findsOneWidget);
    expect(find.text('#12'), findsOneWidget);
    expect(find.text('FAILED'), findsOneWidget);
    expect(find.textContaining('AI Engine không phản hồi'), findsOneWidget);

    // Run: thuật toán, trạng thái, solve_ms, n_req, thiếu kWh, version.
    expect(find.text('#5'), findsOneWidget);
    expect(find.text('FALLBACK'), findsOneWidget);
    expect(find.text('LLF'), findsOneWidget);
    expect(find.text('1,34 s'), findsOneWidget);
    expect(find.text('412'), findsOneWidget);
    expect(find.text('3,4'), findsOneWidget);
    expect(find.text('v7'), findsWidgets);
    expect(find.text('10/12 17:45'), findsOneWidget);
    expect(find.text('OPTIMAL'), findsOneWidget);
    expect(find.text('120 ms'), findsOneWidget);
  });

  testWidgets(
    'event DEAD (hết lượt thử) hiện cảnh báo đỏ kèm cụm bị ảnh hưởng',
    (tester) async {
      await _open(tester, _fixture);

      expect(
        find.textContaining('3 event hết lượt thử (DEAD) chưa được xếp lịch'),
        findsOneWidget,
      );
      expect(find.textContaining('Hải Châu – Trung tâm: 3'), findsOneWidget);
    },
  );

  testWidgets('run FALLBACK hiện lý do AI trả', (tester) async {
    await _open(tester, _fixture);

    expect(
      find.textContaining('bộ giải chính hết thời gian cho phép'),
      findsOneWidget,
    );
  });

  testWidgets('event chờ hơn 1 giờ: cảnh báo kèm ngày giờ của event cũ nhất', (
    tester,
  ) async {
    await _open(tester, _fixture);

    final warning = find.byKey(const ValueKey('stale-events-warning'));
    expect(warning, findsOneWidget);
    expect(
      find.descendant(
        of: warning,
        matching: find.textContaining('Hải Châu – Trung tâm (từ 10/12 18:01)'),
      ),
      findsOneWidget,
    );
  });

  testWidgets('event vừa vào hàng đợi: chỉ hiện giờ, không cảnh báo', (
    tester,
  ) async {
    final recent = DateTime.now().subtract(const Duration(minutes: 5));
    await _open(tester, (request) async {
      if (request.url.path == '/api/v1/admin/jobs') {
        final jobs = jsonDecode(jsonEncode(_jobs)) as Map<String, dynamic>;
        ((jobs['queue'] as List).first as Map)['oldest_pending_at'] = recent
            .toUtc()
            .toIso8601String();
        return _json(jobs);
      }
      return _fixture(request);
    });

    expect(find.byKey(const ValueKey('stale-events-warning')), findsNothing);
    expect(find.textContaining('10/12 18:01'), findsNothing);
  });

  testWidgets('không có event DEAD thì không có cảnh báo', (tester) async {
    await _open(tester, (request) async {
      if (request.url.path == '/api/v1/admin/jobs') {
        final jobs = jsonDecode(jsonEncode(_jobs)) as Map<String, dynamic>;
        (jobs['totals'] as Map)['dead_events'] = 0;
        for (final row in jobs['queue'] as List) {
          (row as Map)['dead_events'] = 0;
        }
        return _json(jobs);
      }
      return _fixture(request);
    });

    expect(find.textContaining('(DEAD)'), findsNothing);
  });

  testWidgets('hệ thống chưa có job và run hiện trạng thái rỗng rõ ràng', (
    tester,
  ) async {
    await _open(tester, (request) async {
      return switch (request.url.path) {
        '/api/v1/admin/jobs' => _json({
          'as_of': '2026-12-10T18:05:00+07:00',
          'queue': const [],
          'totals': {
            'queued_jobs': 0,
            'running_jobs': 0,
            'failed_jobs': 0,
            'pending_events': 0,
            'retrying_events': 0,
            'dead_events': 0,
            'queue_depth': 0,
          },
          'count': 0,
          'jobs': const [],
        }),
        _ => _json({
          'as_of': '2026-12-10T18:05:00+07:00',
          'count': 0,
          'runs': const [],
          'summary': {
            'total_runs': 0,
            'fallback_count': 0,
            'avg_solve_ms': null,
            'max_solve_ms': null,
            'by_status': const {},
          },
        }),
      };
    });

    expect(find.text('Chưa có cụm điều phối.'), findsOneWidget);
    expect(find.text('Chưa có job tối ưu nào.'), findsOneWidget);
    expect(find.text('Chưa có lượt tối ưu vận hành nào.'), findsOneWidget);
    expect(find.text('0 / 0'), findsNWidgets(2));
    expect(find.text('—'), findsOneWidget);
  });

  testWidgets('lỗi máy chủ hiện message tiếng Việt và thử lại được', (
    tester,
  ) async {
    var failing = true;
    final paths = await _open(tester, (request) async {
      if (failing) {
        return _json({
          'detail': {
            'code': 'DATABASE_UNAVAILABLE',
            'message': 'Cơ sở dữ liệu tạm thời không khả dụng',
          },
        }, 503);
      }
      return _fixture(request);
    });

    expect(
      find.text('Cơ sở dữ liệu tạm thời không khả dụng (HTTP 503)'),
      findsOneWidget,
    );
    expect(find.text('#13'), findsNothing);

    failing = false;
    final before = paths.length;
    await tester.tap(find.text('Thử lại'));
    await tester.pumpAndSettle();

    expect(paths.length, greaterThan(before));
    expect(find.text('#13'), findsOneWidget);
    expect(find.textContaining('HTTP 503'), findsNothing);
  });
}
