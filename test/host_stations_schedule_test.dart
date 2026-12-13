import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:ev_sharegrid/widgets/portal_data.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

ApiClient _host(Object? Function(http.Request) reply) => ApiClient(
  client: MockClient((request) async {
    final body = switch (request.url.path) {
      '/api/v1/auth/login' => {'access_token': 'fixture-token'},
      '/api/v1/auth/me' => {'user_id': 7, 'role': 'HOST'},
      _ => reply(request),
    };
    return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
  }),
);

Map<String, dynamic> _station(
  int id,
  String name, {
  String status = 'ACTIVE',
  String province = 'Đà Nẵng',
  List<Map<String, dynamic>> ports = const [],
}) => {
  'station_id': id,
  'cluster_id': 1,
  'name': name,
  'address': '$id Bạch Đằng',
  'province': province,
  'status': status,
  'verified': status == 'ACTIVE',
  'station_power_kw': 22,
  'is_24h': true,
  'lat': 16.07,
  'lng': 108.22,
  'ports': ports,
};

final _stations = [
  _station(
    3,
    'Trạm Bạch Đằng',
    ports: [
      {'port_id': 31, 'port_code': 'P2', 'status': 'ACTIVE'},
      {'port_id': 30, 'port_code': 'P1', 'status': 'ACTIVE'},
      {'port_id': 32, 'port_code': 'P10', 'status': 'ACTIVE'},
    ],
  ),
  _station(9, 'Trạm Ninh Kiều', status: 'PENDING', province: 'Cần Thơ'),
  _station(12, 'Trạm Hòa Khánh', status: 'MAINTENANCE'),
];

Future<void> _open(WidgetTester tester, ApiClient client, String path) async {
  tester.view.physicalSize = const Size(1440, 2400);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  await client.login(email: 'host@example.test', password: 'fixture');
  await tester.pumpWidget(EvShareGridApp(initialLocation: path, api: client));
  await tester.pumpAndSettle();
}

List<String> _titles(WidgetTester tester) => tester
    .widgetList<Text>(find.byType(Text))
    .map((text) => text.data ?? '')
    .where((text) => RegExp(r'^#\d+ · Trạm').hasMatch(text))
    .toList();

void main() {
  setUpAll(() => AppFonts.enabled = false);
  setUp(() => HostStationMemory.stationId = null);

  group('Trạm của tôi', () {
    testWidgets('trạm mới nhất ở đầu, tìm theo tên và lọc trạng thái', (
      tester,
    ) async {
      await _open(tester, _host((_) => {'data': _stations}), '/host/stations');

      expect(_titles(tester), [
        '#12 · Trạm Hòa Khánh',
        '#9 · Trạm Ninh Kiều',
        '#3 · Trạm Bạch Đằng',
      ]);

      await tester.enterText(
        find.byKey(const ValueKey('host-station-search')),
        'cần thơ',
      );
      await tester.pumpAndSettle();
      expect(_titles(tester), ['#9 · Trạm Ninh Kiều']);

      await tester.enterText(
        find.byKey(const ValueKey('host-station-search')),
        '',
      );
      await tester.tap(find.text('Bảo trì / ngừng'));
      await tester.pumpAndSettle();
      expect(_titles(tester), ['#12 · Trạm Hòa Khánh']);

      await tester.tap(find.text('Bị từ chối / khóa'));
      await tester.pumpAndSettle();
      expect(find.text('Không có trạm khớp bộ lọc.'), findsOneWidget);
    });

    testWidgets('đăng ký trạm: chọn tọa độ bằng cách chạm bản đồ', (
      tester,
    ) async {
      await _open(
        tester,
        _host(
          (request) => switch (request.url.path) {
            '/api/v1/clusters' => {
              'data': [
                {'cluster_id': 1, 'name': 'Hải Châu', 'status': 'ACTIVE'},
              ],
            },
            _ => {'data': _stations},
          },
        ),
        '/host/stations',
      );

      await tester.tap(find.text('Đăng ký trạm mới'));
      await tester.pumpAndSettle();
      await tester.ensureVisible(
        find.byKey(const ValueKey('pick-location-on-map')),
      );
      await tester.tap(find.byKey(const ValueKey('pick-location-on-map')));
      await tester.pumpAndSettle();

      final map = find.byKey(const ValueKey('location-picker-map'));
      expect(map, findsOneWidget);
      await tester.tapAt(tester.getCenter(map));
      await tester.pump(const Duration(milliseconds: 600));
      await tester.pumpAndSettle();
      expect(
        find.textContaining('Vĩ độ 16.05'),
        findsOneWidget,
        reason: 'tọa độ hiện ngay sau khi chạm',
      );
      await tester.tap(find.text('Dùng vị trí này'));
      await tester.pumpAndSettle();

      final lat = tester
          .widgetList<TextFormField>(find.byType(TextFormField))
          .map((field) => field.controller?.text ?? '')
          .where((text) => text.startsWith('16.05'));
      final lng = tester
          .widgetList<TextFormField>(find.byType(TextFormField))
          .map((field) => field.controller?.text ?? '')
          .where((text) => text.startsWith('108.20'));
      expect(lat, hasLength(1));
      expect(lng, hasLength(1));
    });
  });

  group('Lịch sạc tại trạm', () {
    final slots = [
      for (final (port, minute) in const [
        ('P1', 0),
        ('P1', 15),
        ('P2', 30),
        ('P10', 45),
      ])
        {
          'schedule_id': minute,
          'request_id': 40 + minute,
          'request_status': 'CONFIRMED',
          'port_id': 30,
          'port_code': port,
          'slot_start':
              '2026-12-20T10:${minute.toString().padLeft(2, '0')}:00+07:00',
          'slot_end':
              '2026-12-20T10:${(minute + 15).toString().padLeft(2, '0')}:00+07:00',
          'power_kw': 7.0,
          'version': 2,
        },
    ];

    ApiClient client() => _host(
      (request) => switch (request.url.path) {
        '/api/v1/host/stations/3/schedule' => {
          'station_id': 3,
          'slot_minutes': 15,
          'slots': slots,
        },
        _ => {'data': _stations},
      },
    );

    testWidgets('lưới cổng × slot hiện P1, P2, P10 theo đúng thứ tự', (
      tester,
    ) async {
      await _open(tester, client(), '/host/schedule?stationId=3');

      expect(find.text('Sử dụng cổng theo slot 15 phút'), findsOneWidget);
      final rows = tester
          .widgetList<Text>(find.byType(Text))
          .map((text) => text.data)
          .where((text) => const ['P1', 'P2', 'P10'].contains(text))
          .toList();
      expect(rows, ['P1', 'P2', 'P10']);
      expect(find.byKey(const ValueKey('grid-P1-0')), findsOneWidget);
      expect(find.byKey(const ValueKey('grid-P10-3')), findsOneWidget);
      expect(find.textContaining('Cổng P1 ·'), findsNWidgets(2));
      expect(find.textContaining('Cổng #'), findsNothing);
    });

    testWidgets('nhớ trạm đã chọn khi chuyển sang trang khác của chủ trạm', (
      tester,
    ) async {
      await _open(tester, client(), '/host/schedule?stationId=9');
      expect(HostStationMemory.stationId, 9);

      await _open(tester, client(), '/host/ports');

      expect(find.textContaining('#9 · Trạm Ninh Kiều'), findsWidgets);
    });
  });
}
