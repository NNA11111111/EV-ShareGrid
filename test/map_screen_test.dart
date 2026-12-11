import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

String _hhmm(DateTime wall) =>
    '${wall.hour.toString().padLeft(2, '0')}:'
    '${wall.minute.toString().padLeft(2, '0')}';

/// Dòng `GET /stations` (ticket 13). Trạm đóng cửa có khung mở 2–3 giờ sau
/// lúc chạy test (giờ Việt Nam), nên luôn đang đóng.
List<Map<String, dynamic>> _stations() {
  final wall = DateTime.now().toUtc().add(const Duration(hours: 7));
  Map<String, dynamic> row(
    int id,
    String name, {
    String status = 'ACTIVE',
    String vehicleType = 'ALL',
    List<String> connectors = const ['CCS2'],
    double distanceKm = 1,
    bool is24h = true,
    String? open,
    String? close,
  }) => {
    'station_id': id,
    'cluster_id': 1,
    'name': name,
    'address': 'Đà Nẵng',
    'status': status,
    'lat': 16.06,
    'lng': 108.22,
    'supported_vehicle_type': vehicleType,
    'connector_types': connectors,
    'is_24h': is24h,
    'open_time': open,
    'close_time': close,
    'distance_km': distanceKm,
    'port_count': 4,
    'active_ports': 3,
    'free_ports': 2,
    'current_price_vnd': 2700.0,
    'current_tariff_tier': 'NORMAL',
    'service_fee_vnd': 10000.0,
  };
  return [
    row(1, 'Trạm Ô tô Gần', vehicleType: 'CAR', distanceKm: 1.2),
    row(
      2,
      'Trạm Xe máy',
      vehicleType: 'MOTORBIKE',
      connectors: ['AC_HOME'],
      distanceKm: 3.5,
    ),
    row(
      3,
      'Trạm Đóng Cửa',
      connectors: ['CCS2', 'Type2'],
      distanceKm: 8,
      is24h: false,
      open: '${_hhmm(wall.add(const Duration(hours: 2)))}:00',
      close: '${_hhmm(wall.add(const Duration(hours: 3)))}:00',
    ),
    row(4, 'Trạm Xa', connectors: ['Type2'], distanceKm: 20),
    row(5, 'Trạm Chờ Duyệt', status: 'PENDING'),
  ];
}

const _names = [
  'Trạm Ô tô Gần',
  'Trạm Xe máy',
  'Trạm Đóng Cửa',
  'Trạm Xa',
  'Trạm Chờ Duyệt',
];

/// Backend giả: luôn trả đủ danh sách, ghi lại query của `GET /stations`.
class _Backend {
  final queries = <Map<String, String>>[];

  late final api = ApiClient(
    client: MockClient((request) async {
      if (request.url.path == '/api/v1/stations') {
        queries.add(request.url.queryParameters);
      }
      final body = switch (request.url.path) {
        '/api/v1/auth/login' => {'access_token': 'fixture-token'},
        '/api/v1/auth/me' => {'user_id': 5, 'role': 'USER', 'vehicles': []},
        '/api/v1/stations' => {'data': _stations()},
        _ => {'data': []},
      };
      return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
    }),
  );
}

Future<_Backend> _openMap(WidgetTester tester) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = const Size(430, 3000);
  addTearDown(tester.view.reset);
  final backend = _Backend();
  await backend.api.login(email: 'user@example.test', password: 'fixture');
  await tester.pumpWidget(
    EvShareGridApp(initialLocation: '/map', api: backend.api),
  );
  await tester.pumpAndSettle();
  return backend;
}

Future<void> _tapKey(WidgetTester tester, String key) async {
  await tester.tap(find.byKey(ValueKey(key)));
  await tester.pumpAndSettle();
}

/// Tên trạm đang có trong danh sách kết quả.
Set<String> _listed() => {
  for (final name in _names)
    if (find
        .descendant(of: find.byType(ListTile), matching: find.text(name))
        .evaluate()
        .isNotEmpty)
      name,
};

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('mặc định chỉ hiện trạm ACTIVE; tắt bộ lọc thì hiện trạm khác', (
    tester,
  ) async {
    await _openMap(tester);

    expect(_listed(), {
      'Trạm Ô tô Gần',
      'Trạm Xe máy',
      'Trạm Đóng Cửa',
      'Trạm Xa',
    });

    await _tapKey(tester, 'filter-active');
    expect(_listed(), contains('Trạm Chờ Duyệt'));
  });

  testWidgets('lọc loại xe: Xe máy bỏ trạm chỉ nhận ô tô, gửi vehicle_type', (
    tester,
  ) async {
    final backend = await _openMap(tester);

    await _tapKey(tester, 'filter-vehicle-MOTORBIKE');

    expect(_listed(), {'Trạm Xe máy', 'Trạm Đóng Cửa', 'Trạm Xa'});
    expect(backend.queries.last['vehicle_type'], 'MOTORBIKE');
  });

  testWidgets('lọc đầu nối CCS2 chỉ giữ trạm có cổng CCS2 hoạt động', (
    tester,
  ) async {
    final backend = await _openMap(tester);

    await _tapKey(tester, 'filter-connector-CCS2');

    expect(_listed(), {'Trạm Ô tô Gần', 'Trạm Đóng Cửa'});
    expect(backend.queries.last['connector_type'], 'CCS2');
  });

  testWidgets('lọc đang mở cửa bỏ trạm ngoài giờ mở', (tester) async {
    await _openMap(tester);

    await _tapKey(tester, 'filter-open-now');

    expect(_listed(), {'Trạm Ô tô Gần', 'Trạm Xe máy', 'Trạm Xa'});
  });

  testWidgets('lọc khoảng cách 5 km tính từ trung tâm Đà Nẵng', (tester) async {
    final backend = await _openMap(tester);

    await _tapKey(tester, 'filter-distance-5');

    expect(_listed(), {'Trạm Ô tô Gần', 'Trạm Xe máy'});
    final query = backend.queries.last;
    expect(double.parse(query['radius_km']!), 5);
    expect(double.parse(query['lat']!), closeTo(16.0544, 1e-6));
    expect(double.parse(query['lng']!), closeTo(108.2022, 1e-6));
    expect(find.textContaining('trung tâm Đà Nẵng'), findsWidgets);
  });

  testWidgets('mỗi trạm hiện số cổng trống, giá hiện tại và phí dịch vụ', (
    tester,
  ) async {
    await _openMap(tester);

    final tile = find.ancestor(
      of: find.text('Trạm Ô tô Gần'),
      matching: find.byType(ListTile),
    );
    String tileText() => tester
        .widgetList<Text>(
          find.descendant(of: tile, matching: find.byType(Text)),
        )
        .map((text) => text.data ?? text.textSpan?.toPlainText() ?? '')
        .join(' ');
    expect(tileText(), contains('2/4 cổng trống'));
    expect(tileText(), contains('2.700 đ/kWh'));
    expect(tileText(), contains('phí dịch vụ 10.000 đ'));
  });
}
