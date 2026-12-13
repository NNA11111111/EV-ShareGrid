import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:ev_sharegrid/widgets/charts.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// `GET /tariffs` (ticket 06): 24 dòng theo giờ của cụm 2.
Map<String, dynamic> _tariffs() => {
  'cluster_id': 2,
  'data': [
    for (var hour = 0; hour < 24; hour++)
      {
        'hour': hour,
        'start_time': '${hour.toString().padLeft(2, '0')}:00',
        'tariff_tier': hour < 6 ? 'OFF_PEAK' : 'NORMAL',
        'vnd_per_kwh': hour < 6 ? 1620.0 : 2700.0,
      },
  ],
  'rates': {'OFF_PEAK': 1620.0, 'NORMAL': 2700.0},
};

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('chi tiết trạm: cổng, giá hiện tại, phí dịch vụ, biểu giá cụm', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(360, 2400);
    addTearDown(tester.view.reset);
    final urls = <Uri>[];
    final api = ApiClient(
      client: MockClient((request) async {
        urls.add(request.url);
        final body = switch (request.url.path) {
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
                'default_soc_target': 90,
              },
            ],
          },
          '/api/v1/stations/11' => {
            'data': {
              'station_id': 11,
              'cluster_id': 2,
              'name': 'ShareGrid Nguyễn Văn Linh',
              'status': 'ACTIVE',
              'is_24h': true,
              'station_power_kw': 40.0,
              'service_fee_vnd': 10000.0,
              'current_price_vnd': 2700.0,
              'current_tariff_tier': 'NORMAL',
              'port_count': 2,
              'free_ports': 1,
              'ports': [
                {
                  'port_code': 'P1',
                  'connector_type': 'CCS2',
                  'status': 'ACTIVE',
                  'max_power_kw': 22.0,
                },
                {
                  'port_code': 'P2',
                  'connector_type': 'Type2',
                  'status': 'MAINTENANCE',
                  'max_power_kw': 11.0,
                },
              ],
            },
          },
          '/api/v1/tariffs' => _tariffs(),
          _ => {'data': []},
        };
        return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
      }),
    );
    await api.login(email: 'user@example.test', password: 'fixture');
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/station/11', api: api),
    );
    await tester.pumpAndSettle();

    final tariffCall = urls.where((url) => url.path == '/api/v1/tariffs');
    expect(tariffCall.single.queryParameters['cluster_id'], '2');
    final strip = tester.widget<TariffStrip>(find.byType(TariffStrip));
    expect(strip.tariffs, hasLength(24));
    expect(find.textContaining('2.700 đ/kWh'), findsWidgets);
    expect(find.textContaining('1.620 đ/kWh'), findsWidgets);
    expect(find.textContaining('Phí dịch vụ 10.000 đ'), findsOneWidget);
    expect(find.textContaining('1/2 cổng trống'), findsOneWidget);
    expect(find.textContaining('P2 · Type2'), findsOneWidget);
    expect(find.textContaining('MAINTENANCE'), findsOneWidget);

    final label = RegExp(r'^Sạc ngay\nRời (\d{2}:\d{2}) · cần 90%$');
    final quick = find.descendant(
      of: find.byKey(const ValueKey('quick-charge')),
      matching: find.textContaining(label),
    );
    expect(quick, findsOneWidget);
    final text = tester.widget<Text>(quick);
    expect(text.maxLines, 2);
    final leave = label.firstMatch(text.data!)!.group(1);

    await tester.tap(find.byKey(const ValueKey('quick-charge')));
    await tester.pumpAndSettle();
    expect(find.text('Rời lúc'), findsOneWidget);
    expect(
      find.textContaining(RegExp('^Giờ rời: .* · $leave\$')),
      findsOneWidget,
    );
    final target = tester.widget<ChoiceChip>(
      find.byKey(const ValueKey('quick-target-90')),
    );
    expect(target.selected, isTrue);
  });
}
