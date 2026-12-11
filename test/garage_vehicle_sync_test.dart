import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

const _model = {
  'model_id': 5,
  'brand': 'VinFast',
  'model_name': 'VF 5 Plus',
  'connector_type': 'CCS2',
  'battery_kwh': 37.23,
  'max_kw': 50,
};

/// Fake backend that keeps the account's vehicles in memory, so `/auth/me`
/// reflects every write made through `/vehicles`.
ApiClient _backend(List<Map<String, dynamic>> vehicles) => ApiClient(
  client: MockClient((request) async {
    final path = request.url.path;
    final Object body = switch ((request.method, path)) {
      ('POST', '/api/v1/auth/login') => {'access_token': 'fixture-token'},
      ('GET', '/api/v1/auth/me') => {
        'user_id': 3,
        'role': 'USER',
        'full_name': 'User thử nghiệm',
        'vehicles': vehicles,
      },
      ('GET', '/api/v1/vehicles') => {'data': vehicles},
      ('GET', '/api/v1/vehicle-models') => {
        'data': [_model],
      },
      ('POST', '/api/v1/vehicles') => () {
        final fields = jsonDecode(request.body) as Map<String, dynamic>;
        final vehicle = {
          ..._model,
          'vehicle_id': 40 + vehicles.length,
          'plate_number': fields['license_plate'],
          'nickname': fields['nickname'],
          'is_default': fields['is_default'],
          'default_soc_target': fields['default_soc_target'],
        };
        vehicles.add(vehicle);
        return vehicle;
      }(),
      ('GET', '/api/v1/stations') => {'data': <Object>[]},
      _ => throw StateError('Unexpected ${request.method} $path'),
    };
    return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
  }),
);

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('thêm xe ở Garage thì màn đặt lịch thấy xe mới ngay', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(430, 1000);
    addTearDown(tester.view.reset);
    final client = _backend([]);
    await client.login(email: 'user@example.test', password: 'fixture');
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/garage', api: client),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.text('+ Thêm xe'));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.widgetWithText(TextFormField, 'Biển số xe'),
      '43A-123.45',
    );
    await tester.enterText(
      find.widgetWithText(TextFormField, 'Tên gợi nhớ (tùy chọn)'),
      'Xe đi làm',
    );
    await tester.tap(find.text('Đặt làm xe mặc định'));
    await tester.tap(find.text('Thêm xe'));
    await tester.pumpAndSettle();

    GoRouter.of(tester.element(find.text('Xe của tôi'))).go('/booking');
    await tester.pumpAndSettle();

    expect(find.text('Tài khoản chưa có xe thật để đặt lịch.'), findsNothing);
    expect(find.text('Xe đi làm · 43A-123.45 (mặc định)'), findsOneWidget);
  });
}
