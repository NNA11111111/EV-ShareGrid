import 'dart:async';
import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:ev_sharegrid/widgets/common.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// `GET /notifications` row for a port fault that moved request 31 from
/// P1 18:00–18:30 to P2 19:00–19:30 (shape: ticket 15 SCHEDULE_DIFF).
final _diffRow = {
  'notif_id': 57,
  'request_id': 31,
  'type': 'SCHEDULE_CHANGED',
  'title': 'Lịch sạc đã thay đổi',
  'body':
      'Lịch sạc đã chuyển sang phiên bản 8. Trước: cổng P1 18:00–18:30 '
      '(10/12). Sau: cổng P2 19:00–19:30 (10/12).',
  'channel': 'APP_PUSH',
  'created_at': '2026-12-10T17:20:00.123+07:00',
  'read_at': null,
  'payload': {
    'kind': 'SCHEDULE_DIFF',
    'version': 8,
    'previous_version': 7,
    'run_id': 5,
    'job_id': 13,
    'cluster_id': 1,
    'reason': {
      'codes': ['PORT_FAULT'],
      'message': 'một cổng sạc chuyển sang bảo trì hoặc ngừng hoạt động',
    },
    'old': {
      'segments': [
        {
          'port_id': 3,
          'port_code': 'P1',
          'slots': 2,
          'start': '2026-12-10T18:00:00+07:00',
          'end': '2026-12-10T18:30:00+07:00',
        },
      ],
      'port_codes': ['P1'],
      'start': '2026-12-10T18:00:00+07:00',
      'end': '2026-12-10T18:30:00+07:00',
    },
    'new': {
      'segments': [
        {
          'port_id': 4,
          'port_code': 'P2',
          'slots': 2,
          'start': '2026-12-10T19:00:00+07:00',
          'end': '2026-12-10T19:30:00+07:00',
        },
      ],
      'port_codes': ['P2'],
      'start': '2026-12-10T19:00:00+07:00',
      'end': '2026-12-10T19:30:00+07:00',
    },
    'shortfall_kwh': {'old': 0.0, 'new': 0.2},
  },
};

final _readRow = {
  'notif_id': 50,
  'request_id': null,
  'type': 'BOOKING_CONFIRMED',
  'title': 'Đã xác nhận',
  'body': 'Lịch cũ',
  'channel': 'APP_PUSH',
  'created_at': '2026-12-09T08:00:00+07:00',
  'read_at': '2026-12-09T09:00:00+07:00',
  'payload': null,
};

class _Backend {
  final calls = <String>[];
  final aborts = <Future<void>>[];

  late final client = ApiClient(
    baseUrl: 'https://api.example.test',
    client: MockClient.streaming((request, _) async {
      final path = request.url.path;
      calls.add('${request.method} $path');
      if (path == '/api/v1/notifications/stream') {
        // Stays open until the feed aborts it.
        final controller = StreamController<List<int>>();
        if (request is http.Abortable) {
          final trigger = request.abortTrigger!.then((_) => controller.close());
          aborts.add(trigger);
        }
        return http.StreamedResponse(controller.stream, 200);
      }
      final body = switch (path) {
        '/api/v1/auth/login' => {'access_token': 'fixture'},
        '/api/v1/auth/me' => {
          'user_id': 3,
          'role': 'USER',
          'vehicles': [
            {
              'vehicle_id': 1,
              'model_id': 1,
              'plate_number': '43A-000.01',
              'nickname': 'Xe 1',
              'is_default': true,
              'brand': 'VinFast',
              'model_name': 'VF 5 Plus',
              'connector_type': 'CCS2',
              'battery_kwh': 37.23,
              'max_kw': 50,
            },
          ],
        },
        '/api/v1/notifications' => {
          'count': 2,
          'notifications': [_diffRow, _readRow],
        },
        '/api/v1/stations' || '/api/v1/tariffs' => {'data': []},
        '/api/v1/requests/me' => {'data': []},
        _ => throw StateError('Unexpected ${request.method} $path'),
      };
      return http.StreamedResponse(
        Stream.value(utf8.encode(jsonEncode(body))),
        200,
      );
    }),
  );
}

Future<_Backend> _open(WidgetTester tester, String location) async {
  final backend = _Backend();
  await tester.runAsync(
    () => backend.client.login(email: 'u@example.test', password: 'fixture'),
  );
  await tester.pumpWidget(
    EvShareGridApp(initialLocation: location, api: backend.client),
  );
  await tester.pumpAndSettle();
  return backend;
}

int _streams(_Backend backend) =>
    backend.calls.where((c) => c.endsWith('/stream')).length;

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('thông báo đổi lịch hiện cổng/giờ cũ → mới, lý do, version', (
    tester,
  ) async {
    final backend = await _open(tester, '/notifications');

    expect(find.text('Lịch sạc đã thay đổi'), findsOneWidget);
    expect(find.text('Phiên bản 7 → 8'), findsOneWidget);
    expect(find.text('Trước: cổng P1 · 18:00–18:30'), findsOneWidget);
    expect(find.text('Sau: cổng P2 · 19:00–19:30'), findsOneWidget);
    expect(
      find.text('Lý do: một cổng sạc chuyển sang bảo trì hoặc ngừng hoạt động'),
      findsOneWidget,
    );
    expect(find.text('Điện còn thiếu: 0 → 0,2 kWh'), findsOneWidget);
    expect(find.text('1 chưa đọc'), findsOneWidget);
    expect(_streams(backend), 1);

    await tester.pumpWidget(const SizedBox());
    expect(backend.aborts, hasLength(1));
  });

  testWidgets('màn ẩn thì dừng luồng, hiện lại thì nối lại', (tester) async {
    final backend = await _open(tester, '/notifications');
    expect(_streams(backend), 1);

    for (final state in [
      AppLifecycleState.inactive,
      AppLifecycleState.hidden,
    ]) {
      tester.binding.handleAppLifecycleStateChanged(state);
    }
    await tester.pump();
    expect(backend.aborts, hasLength(1));

    for (final state in [
      AppLifecycleState.inactive,
      AppLifecycleState.resumed,
    ]) {
      tester.binding.handleAppLifecycleStateChanged(state);
    }
    await tester.pump();
    expect(_streams(backend), 2);

    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('Home hiện badge số thông báo chưa đọc', (tester) async {
    await _open(tester, '/home');

    final bell = tester.widget<CircleIconButton>(
      find.widgetWithIcon(CircleIconButton, AppIcons.bell),
    );
    expect(bell.badge, isTrue);
    expect(bell.tooltip, 'Thông báo (1 chưa đọc)');

    await tester.pumpWidget(const SizedBox());
  });
}
