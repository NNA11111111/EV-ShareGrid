import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/screens/user/schedule_result_screen.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

Map<String, dynamic> _option(String kind, double kwh, String text) => {
  'kind': kind,
  'station_id': kind == 'OTHER_STATION' ? '25' : '24',
  'arrival_time': '2026-11-23T08:00:00+07:00',
  'departure_time': '2026-11-23T09:00:00+07:00',
  'expected_kwh': kwh,
  'shortfall_kwh': 10 - kwh,
  'estimated_cost_vnd': 24000,
  'explanation': text,
};

final _feasibility = {
  'request_id': '31',
  'status': 'PARTIAL',
  'energy_needed_kwh': 10,
  'requested': _option(
    'AS_REQUESTED',
    4,
    'Cổng 24 cấp 4 kWh, còn thiếu 6 kWh.',
  ),
  'alternatives': [
    _option('OTHER_STATION', 10, 'Sạc ở trạm 25 cùng cụm: đủ nhu cầu.'),
    _option('SHIFT_TIME', 8, 'Dời sang 09:00-10:00: còn thiếu 2 kWh.'),
  ],
  'commitments_kept': true,
  'solve_ms': 12,
};

ApiClient _client() => ApiClient(
  client: MockClient((request) async {
    final body = switch (request.url.path) {
      '/api/v1/auth/login' => {'access_token': 'test-token'},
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
      '/api/v1/requests' => {
        'request_id': 31,
        'status': 'accepted',
        'feasibility': _feasibility,
      },
      '/api/v1/requests/31/schedule' => {
        'request_id': 31,
        'status': 'CONFIRMED',
        'committed_kwh': 8.5,
        'commit_until': '2026-11-23T02:00:00Z',
        'hourly_rounding': true,
        'slots': [
          {'slot_start': '2026-11-23T01:00:00Z', 'power_kw': 5, 'port_id': 24},
        ],
      },
      final path => throw StateError('Unexpected request $path'),
    };
    return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
  }),
);

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('thẻ khả thi hiện trạng thái và các phương án', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: FeasibilityCard(feasibility: _feasibility),
          ),
        ),
      ),
    );

    expect(find.text('Thiếu một phần'), findsOneWidget);
    expect(find.textContaining('4/10 kWh'), findsOneWidget);
    expect(find.text('Trạm khác cùng cụm'), findsOneWidget);
    expect(find.text('Dời giờ'), findsOneWidget);
    expect(find.text('10 kWh dự kiến'), findsOneWidget);
    expect(find.text('8 kWh dự kiến'), findsOneWidget);
  });

  testWidgets('kết quả lịch hiện cam kết kWh và phương án khi đặt', (
    tester,
  ) async {
    final client = _client();
    await client.login(email: 'user@example.test', password: 'test-input');
    await client.submitBooking(
      userId: 3,
      vehicleId: 10,
      stationId: 24,
      arrivalTime: '2026-11-23T01:00:00Z',
      departureTime: '2026-11-23T02:00:00Z',
      socNow: 30,
      socTarget: 80,
      idempotencyKey: 'booking-n06',
      hourlyRounding: true,
    );
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/schedule', api: client),
    );
    await tester.pumpAndSettle();

    expect(tester.takeException(), isNull);
    await tester.scrollUntilVisible(find.text('Cam kết điện năng'), 200);
    expect(find.text('Cam kết điện năng'), findsOneWidget);
    expect(find.textContaining('Đã cam kết 8.50 kWh'), findsOneWidget);
    expect(find.textContaining('Làm tròn theo giờ'), findsOneWidget);
    await tester.scrollUntilVisible(find.text('Phương án khác'), 200);
    expect(find.text('Kiểm tra khả thi khi đặt'), findsOneWidget);
    expect(find.text('Trạm khác cùng cụm'), findsOneWidget);
  });
}
