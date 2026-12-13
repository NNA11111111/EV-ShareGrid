import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:ev_sharegrid/widgets/common.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// Fake backend for one request (#31) moving through the session lifecycle.
class _Backend {
  String status = 'CONFIRMED';
  num? committedKwh;
  final calls = <String>[];
  Object? lateBody;

  Map<String, dynamic> get _row => {
    'request_id': 31,
    'station_name': 'Trạm Bạch Đằng',
    'status': status,
    'arrival_time': '2026-12-10T17:00:00+07:00',
    'departure_time': '2026-12-10T20:00:00+07:00',
    'committed_kwh': committedKwh,
  };

  Map<String, dynamic> get _progress => {
    'request_id': 31,
    'status': status,
    'session_id': 9,
    'port_code': 'P1',
    'energy_needed_kwh': 20.0,
    'energy_delivered_kwh': 6.1,
    'remaining_kwh': 13.9,
    'soc_start': 20.0,
    'soc_estimated': 34.75,
    'soc_target': 80.0,
    'power_kw': 7.0,
    'time_remaining_minutes': 67,
    'is_simulated': true,
    'source': 'SCHEDULE_ESTIMATE',
  };

  late final client = ApiClient(
    client: MockClient((request) async {
      final path = request.url.path;
      calls.add('${request.method} $path');
      final (code, body) = switch ((request.method, path)) {
        (_, '/api/v1/auth/login') => (200, {'access_token': 'fixture'}),
        (_, '/api/v1/auth/me') => (200, {'user_id': 3, 'role': 'USER'}),
        ('GET', '/api/v1/requests/me') => (
          200,
          {
            'data': [_row],
          },
        ),
        ('POST', '/api/v1/requests/31/checkin') => _move(
          'CONFIRMED',
          'CHARGING',
          {'request_id': 31, 'session_id': 9, 'port_id': 42},
        ),
        ('GET', '/api/v1/requests/31/progress') => (200, _progress),
        ('POST', '/api/v1/requests/31/stop') => _move('CHARGING', 'DONE', {
          'request_id': 31,
          'previous_status': 'CHARGING',
          'session_id': 9,
          'energy_kwh': 6.1,
          'soc_end': 34.75,
          'stop_reason': 'USER_STOPPED',
          'is_simulated': true,
          'job_id': 13,
        }),
        ('POST', '/api/v1/requests/31/late') => _late(request),
        _ => throw StateError('Unexpected ${request.method} $path'),
      };
      return http.Response.bytes(utf8.encode(jsonEncode(body)), code);
    }),
  );

  (int, Map<String, dynamic>) _move(
    String from,
    String to,
    Map<String, dynamic> body,
  ) {
    if (status != from) {
      return (
        409,
        {
          'detail': {
            'code': 'INVALID_TRANSITION',
            'message':
                'Không thể chuyển khi yêu cầu đang ở trạng thái $status.',
          },
        },
      );
    }
    status = to;
    return (200, {...body, 'status': to});
  }

  (int, Map<String, dynamic>) _late(http.Request request) {
    lateBody = jsonDecode(request.body);
    return (
      200,
      {
        'request_id': 31,
        'status': status,
        'previous_arrival_time': '2026-12-10T17:00:00+07:00',
        'arrival_time': '2026-12-10T17:30:00+07:00',
        'departure_time': '2026-12-10T20:00:00+07:00',
        'job_id': 14,
      },
    );
  }
}

Future<_Backend> _open(
  WidgetTester tester, {
  String status = 'CONFIRMED',
  num? committedKwh,
}) async {
  final backend = _Backend()
    ..status = status
    ..committedKwh = committedKwh;
  await backend.client.login(email: 'user@example.test', password: 'fixture');
  await tester.pumpWidget(
    EvShareGridApp(initialLocation: '/sessions', api: backend.client),
  );
  await tester.pumpAndSettle();
  return backend;
}

/// Scrolls [finder] clear of the floating tab bar before tapping it.
Future<void> _tapVisible(WidgetTester tester, Finder finder) async {
  await tester.ensureVisible(finder);
  await tester.drag(find.byType(Scrollable).first, const Offset(0, -200));
  await tester.pumpAndSettle();
  await tester.tap(finder);
  await tester.pumpAndSettle();
}

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('Check-in rồi Dừng sạc đưa phiên về Hoàn tất', (tester) async {
    final backend = await _open(tester);
    expect(find.widgetWithText(Pill, 'Đã xác nhận'), findsOneWidget);

    await tester.tap(find.text('Check-in tại trạm'));
    await tester.pumpAndSettle();

    expect(find.widgetWithText(Pill, 'Đang sạc'), findsOneWidget);
    expect(find.text('Mô phỏng'), findsOneWidget);
    expect(find.text('Pin ~35% / 80%'), findsOneWidget);
    expect(find.text('Đã nạp 6,1 kWh'), findsOneWidget);
    expect(find.text('Còn 67 phút'), findsOneWidget);
    expect(find.text('Check-in tại trạm'), findsNothing);

    await _tapVisible(tester, find.text('Dừng sạc'));
    // Stopping is irreversible, so it asks first.
    expect(backend.calls, isNot(contains('POST /api/v1/requests/31/stop')));
    await tester.tap(find.widgetWithText(FilledButton, 'Dừng sạc'));
    await tester.pumpAndSettle();

    expect(backend.calls, contains('POST /api/v1/requests/31/stop'));
    expect(find.widgetWithText(Pill, 'Hoàn tất'), findsOneWidget);
    expect(find.widgetWithText(Pill, 'Đang sạc'), findsNothing);
    expect(find.text('Dừng sạc'), findsNothing);
  });

  testWidgets('Báo đến trễ gửi số phút và hiện giờ đến mới', (tester) async {
    final backend = await _open(tester, status: 'SCHEDULED');
    expect(find.widgetWithText(Pill, 'Đã xếp lịch'), findsOneWidget);

    await _tapVisible(tester, find.text('Báo đến trễ'));
    await tester.tap(find.text('Trễ 30 phút'));
    await tester.pumpAndSettle();

    expect(backend.lateBody, {'delay_minutes': 30});
    expect(find.textContaining('giờ đến mới 17:30'), findsOneWidget);
    expect(find.textContaining('cụm đang được tối ưu lại'), findsOneWidget);
  });

  testWidgets('Báo đến trễ khi lịch có cam kết kWh: cảnh báo sẽ bỏ cam kết', (
    tester,
  ) async {
    await _open(tester, committedKwh: 8.75);

    await _tapVisible(tester, find.text('Báo đến trễ'));

    final warning = find.byKey(const ValueKey('late-commitment-warning'));
    expect(warning, findsOneWidget);
    expect(
      find.descendant(of: warning, matching: find.textContaining('8,75 kWh')),
      findsOneWidget,
    );
    expect(
      find.descendant(
        of: warning,
        matching: find.textContaining('sẽ bỏ cam kết'),
      ),
      findsOneWidget,
    );
  });

  testWidgets('Báo đến trễ khi chưa cam kết: không có cảnh báo', (
    tester,
  ) async {
    await _open(tester, status: 'SCHEDULED');

    await _tapVisible(tester, find.text('Báo đến trễ'));

    expect(find.byKey(const ValueKey('late-commitment-warning')), findsNothing);
  });

  testWidgets('Lỗi chuyển trạng thái hiện thông điệp tiếng Việt của API', (
    tester,
  ) async {
    final backend = await _open(tester);
    backend.status = 'NO_SHOW'; // the sweeper ran in between

    await tester.tap(find.text('Check-in tại trạm'));
    await tester.pumpAndSettle();

    expect(
      find.textContaining('Không thể chuyển khi yêu cầu đang ở trạng thái'),
      findsOneWidget,
    );
    expect(find.widgetWithText(Pill, 'Không đến'), findsOneWidget);
  });
}
