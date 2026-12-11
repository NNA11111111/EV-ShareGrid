import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

const _motorbike = {
  'model_id': 7,
  'brand': 'VinFast',
  'model_name': 'Feliz S',
  'vehicle_type': 'MOTORBIKE',
  'connector_type': 'AC_HOME',
  'battery_kwh': 3.5,
  'max_kw': 1.0,
};

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('Garage chặn biển số sai loại xe, gửi biển đúng ở dạng chuẩn', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(430, 1000);
    addTearDown(tester.view.reset);
    final vehicles = <Map<String, dynamic>>[];
    final posted = <Map<String, dynamic>>[];
    final client = ApiClient(
      client: MockClient((request) async {
        final Object body = switch ((request.method, request.url.path)) {
          ('POST', '/api/v1/auth/login') => {'access_token': 'fixture-token'},
          ('GET', '/api/v1/auth/me') => {
            'user_id': 3,
            'role': 'USER',
            'vehicles': vehicles,
          },
          ('GET', '/api/v1/vehicles') => {'data': vehicles},
          ('GET', '/api/v1/vehicle-models') => {
            'data': [_motorbike],
          },
          ('POST', '/api/v1/vehicles') => () {
            final fields = jsonDecode(request.body) as Map<String, dynamic>;
            posted.add(fields);
            final vehicle = {
              ..._motorbike,
              'vehicle_id': 50,
              'plate_number': fields['license_plate'],
              'is_default': true,
            };
            vehicles.add(vehicle);
            return vehicle;
          }(),
          _ => {'data': <Object>[]},
        };
        return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
      }),
    );
    await client.login(email: 'user@example.test', password: 'fixture');
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/garage', api: client),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.text('+ Thêm xe'));
    await tester.pumpAndSettle();
    final plateField = find.widgetWithText(TextFormField, 'Biển số xe');

    await tester.enterText(plateField, '43A-123.45');
    await tester.tap(find.text('Thêm xe'));
    await tester.pumpAndSettle();
    expect(posted, isEmpty);
    expect(find.textContaining('Biển số xe máy không hợp lệ'), findsOneWidget);

    await tester.enterText(plateField, '43b1 12345');
    await tester.tap(find.text('Thêm xe'));
    await tester.pumpAndSettle();
    expect(posted, hasLength(1));
    expect(posted.single['license_plate'], '43-B1 123.45');
  });
}
