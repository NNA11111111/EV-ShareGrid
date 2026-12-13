import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// 24 hourly rows shaped like `GET /api/v1/tariffs`, with prices that differ
/// from any value the app could have hard-coded.
List<Map<String, dynamic>> _tariffRows() => [
  for (var hour = 0; hour < 24; hour++)
    hour < 5
        ? {'hour': hour, 'tariff_tier': 'OFF_PEAK', 'vnd_per_kwh': 1111.0}
        : hour >= 18 && hour < 21
        ? {'hour': hour, 'tariff_tier': 'PEAK', 'vnd_per_kwh': 3333.0}
        : {'hour': hour, 'tariff_tier': 'NORMAL', 'vnd_per_kwh': 2222.0},
];

Future<ApiClient> _signedIn({required bool tariffsFail}) async {
  final api = ApiClient(
    client: MockClient((request) async {
      final path = request.url.path;
      if (path == '/api/v1/tariffs' && tariffsFail) {
        return http.Response('{"detail":"Unavailable"}', 503);
      }
      final body = switch (path) {
        '/api/v1/auth/login' => {'access_token': 'fixture-token'},
        '/api/v1/auth/me' => {
          'user_id': 5,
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
        '/api/v1/tariffs' => {'data': _tariffRows()},
        _ => {'data': []},
      };
      return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
    }),
  );
  await api.login(email: 'user@example.test', password: 'fixture');
  return api;
}

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('trang chủ hiện giá từng khung lấy từ /tariffs', (tester) async {
    await tester.pumpWidget(
      EvShareGridApp(
        initialLocation: '/home',
        api: await _signedIn(tariffsFail: false),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Thấp điểm: 1.111 đ/kWh'), findsOneWidget);
    expect(find.text('Bình thường: 2.222 đ/kWh'), findsOneWidget);
    expect(find.text('Cao điểm: 3.333 đ/kWh'), findsOneWidget);
  });

  testWidgets('trang chủ không bịa giá khi /tariffs lỗi', (tester) async {
    await tester.pumpWidget(
      EvShareGridApp(
        initialLocation: '/home',
        api: await _signedIn(tariffsFail: true),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.textContaining('đ/kWh'), findsNothing);
    expect(find.textContaining('Chưa tải được biểu giá'), findsOneWidget);
  });

  testWidgets('onboarding chỉ minh hoạ, không ghi giờ hay giá cố định', (
    tester,
  ) async {
    await tester.pumpWidget(EvShareGridApp(initialLocation: '/onboarding/2'));
    await tester.pumpAndSettle();

    expect(find.text('Minh hoạ'), findsOneWidget);
    expect(find.textContaining('đ/kWh'), findsNothing);
    expect(find.textContaining(RegExp(r'\d{1,2}:\d{2}')), findsNothing);
  });
}
