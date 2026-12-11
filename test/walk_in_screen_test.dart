import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

const _car = {
  'vehicle_id': 5,
  'is_default': true,
  'nickname': 'Xe đi làm',
  'plate_number': '43A-123.45',
  'model_name': 'VF 5 Plus',
  'connector_type': 'CCS2',
  'default_soc_target': 80,
};

Map<String, dynamic> _walkIn(String state, {Map<String, dynamic>? extra}) => {
  'state': state,
  'request_status': 'PENDING',
  'station_id': 10,
  'queued_at': '2026-12-11T17:02:11+07:00',
  'position': null,
  'queue_length': 1,
  'eta': null,
  'eta_source': 'ESTIMATE',
  'held_port_id': null,
  'port_code': null,
  'hold_expires_at': null,
  'hold_minutes': 15,
  ...?extra,
};

/// [reply] returns a JSON body (200, or 202 for the walk-in POST) or a
/// ready [http.Response].
ApiClient _user(Object? Function(http.Request) reply) => ApiClient(
  client: MockClient((request) async {
    final body = switch (request.url.path) {
      '/api/v1/auth/login' => {'access_token': 'fixture-token'},
      '/api/v1/auth/me' => {
        'user_id': 3,
        'role': 'USER',
        'vehicles': [_car],
      },
      _ => reply(request),
    };
    if (body is http.Response) return body;
    final status = request.url.path == '/api/v1/requests/walk-in' ? 202 : 200;
    return http.Response.bytes(utf8.encode(jsonEncode(body)), status);
  }),
);

Future<void> _open(WidgetTester tester, ApiClient client, String path) async {
  await client.login(email: 'user@example.test', password: 'fixture');
  await tester.pumpWidget(EvShareGridApp(initialLocation: path, api: client));
  await tester.pumpAndSettle();
}

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('vào hàng chờ tại trạm, thấy vị trí + ETA rồi được giữ cổng', (
    tester,
  ) async {
    Map<String, dynamic>? sent;
    var walkIn = _walkIn(
      'WAITING',
      extra: {
        'position': 2,
        'queue_length': 3,
        'eta': '2026-12-11T17:45:00+07:00',
      },
    );
    var jobStatus = 'QUEUED';
    final client = _user((request) {
      switch ((request.method, request.url.path)) {
        case ('POST', '/api/v1/requests/walk-in'):
          sent = jsonDecode(request.body) as Map<String, dynamic>;
          return {
            'request_id': 31,
            'job_id': 12,
            'status': 'QUEUED',
            'walk_in': walkIn,
          };
        case ('GET', '/api/v1/requests/31/walk-in'):
          return {'request_id': 31, 'walk_in': walkIn};
        case ('GET', '/api/v1/jobs/12'):
          return {'job_id': 12, 'status': jobStatus, 'request_id': 31};
      }
      throw StateError('Unexpected ${request.method} ${request.url}');
    });
    await _open(tester, client, '/walk-in?stationId=10');

    expect(find.widgetWithText(TextFormField, '10'), findsOneWidget);
    await tester.tap(find.text('Vào hàng chờ'));
    await tester.pumpAndSettle();

    expect(sent?['user_id'], 3);
    expect(sent?['vehicle_id'], 5);
    expect(sent?['station_id'], 10);
    expect(sent?['soc_now'], 30);
    expect(sent?['soc_target'], 80);
    expect(sent, isNot(contains('arrival_time')));
    expect(sent?['departure_time'] as String, endsWith('+07:00'));
    final departure = DateTime.parse(sent?['departure_time'] as String);
    expect(
      departure.difference(DateTime.now()).inMinutes,
      inInclusiveRange(118, 121),
    );
    expect(sent?['idempotency_key'], isNotEmpty);
    expect(find.text('Vị trí 2 / 3'), findsOneWidget);
    expect(find.textContaining('17:45 (ước tính)'), findsOneWidget);

    walkIn = _walkIn(
      'HELD',
      extra: {
        'held_port_id': 41,
        'port_code': 'P2',
        'hold_expires_at': '2026-12-11T17:35:00+07:00',
      },
    );
    jobStatus = 'COMPLETED';
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();

    expect(
      find.textContaining('Đã giữ cổng P2 cho bạn tới 17:35'),
      findsOneWidget,
    );
    expect(find.text('Xem lịch sạc'), findsOneWidget);
  });

  testWidgets('trạm không hợp đầu nối thì hiện message máy chủ', (
    tester,
  ) async {
    final client = _user(
      (request) => http.Response.bytes(
        utf8.encode(
          jsonEncode({
            'detail': {
              'code': 'CONNECTOR_MISMATCH',
              'message': 'Trạm không có cổng CCS2 cho xe của bạn.',
              'details': {},
              'suggestions': [],
            },
          }),
        ),
        422,
      ),
    );
    await _open(tester, client, '/walk-in');

    await tester.enterText(
      find.widgetWithText(TextFormField, 'Mã trạm (in trên trạm/QR)'),
      '11',
    );
    await tester.tap(find.text('Vào hàng chờ'));
    await tester.pumpAndSettle();

    expect(
      find.textContaining('Trạm không có cổng CCS2 cho xe của bạn.'),
      findsOneWidget,
    );
    expect(find.text('Vào hàng chờ'), findsOneWidget);
  });
}
