import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// Backend giả dùng chung cho cả ba vai trò: trạm HOST đăng ký nằm trong
/// cùng một bảng mà ADMIN duyệt và USER tìm trên bản đồ.
class _Backend {
  final stations = <int, Map<String, dynamic>>{};
  var _nextId = 31;

  ApiClient client(String role) => ApiClient(
    client: MockClient((request) async {
      final body = _reply(role, request);
      return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
    }),
  );

  Object? _reply(String role, http.Request request) {
    final query = request.url.queryParameters;
    switch ((request.method, request.url.path)) {
      case ('POST', '/api/v1/auth/login'):
        return {'access_token': 'fixture-$role'};
      case ('GET', '/api/v1/auth/me'):
        return {
          'user_id': 7,
          'role': role,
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
        };
      case ('GET', '/api/v1/clusters'):
        return {
          'data': [
            {'cluster_id': 1, 'name': 'Hải Châu – Trung tâm'},
          ],
        };
      case ('POST', '/api/v1/host/stations'):
        expect(role, 'HOST');
        final id = _nextId++;
        stations[id] = {
          ...jsonDecode(request.body) as Map<String, dynamic>,
          'station_id': id,
          'status': 'PENDING',
          'verified': false,
          'ports': [],
        };
        return {'station_id': id, 'status': 'PENDING', 'verified': false};
      case ('GET', '/api/v1/host/stations'):
        return {'data': stations.values.toList()};
      case ('GET', '/api/v1/admin/stations'):
        expect(role, 'ADMIN');
        return {
          'data': [
            for (final s in stations.values)
              if (query['status'] == null || s['status'] == query['status']) s,
          ],
        };
      case ('GET', '/api/v1/stations'):
        return {
          'data': [
            for (final s in stations.values)
              {
                ...s,
                'connector_types': ['CCS2'],
                'is_24h': true,
                'distance_km': 1.0,
                'port_count': 2,
                'active_ports': 2,
                'free_ports': 2,
                'current_price_vnd': 2700.0,
                'current_tariff_tier': 'NORMAL',
              },
          ],
        };
    }
    final verify = RegExp(
      r'^/api/v1/admin/stations/(\d+)/verify$',
    ).firstMatch(request.url.path);
    if (request.method == 'PATCH' && verify != null) {
      expect(role, 'ADMIN');
      final station = stations[int.parse(verify[1]!)]!;
      final verified = (jsonDecode(request.body) as Map)['verified'] as bool;
      station['verified'] = verified;
      station['status'] = verified ? 'ACTIVE' : 'PENDING';
      return {
        'station_id': station['station_id'],
        'status': station['status'],
        'verified': verified,
        'job_id': 9,
      };
    }
    throw StateError('Unexpected ${request.method} ${request.url}');
  }
}

Future<void> _openAs(
  WidgetTester tester,
  _Backend backend,
  String role,
  String path,
) async {
  final client = backend.client(role);
  await client.login(email: '$role@example.test', password: 'fixture');
  await tester.pumpWidget(EvShareGridApp(initialLocation: path, api: client));
  await tester.pumpAndSettle();
}

Future<void> _enter(WidgetTester tester, String label, String text) async {
  final field = find.widgetWithText(TextFormField, label);
  await tester.ensureVisible(field);
  await tester.enterText(field, text);
}

Future<void> _registerStation(WidgetTester tester, _Backend backend) async {
  await _openAs(tester, backend, 'HOST', '/host/stations');
  await tester.tap(find.text('Đăng ký trạm mới'));
  await tester.pumpAndSettle();
  await _enter(tester, 'Tên trạm', 'ShareGrid Mỹ Khê');
  await _enter(tester, 'Địa chỉ', '1 Võ Nguyên Giáp');
  await _enter(tester, 'Trần công suất trạm (kW)', '22');
  await _enter(tester, 'Phí dịch vụ (đ/phiên)', '5000');
  await _enter(tester, 'Vĩ độ · cần khi duyệt trạm', '16.07');
  await _enter(tester, 'Kinh độ · cần khi duyệt trạm', '108.25');
  await tester.tap(find.text('Gửi'));
  await tester.pumpAndSettle();
}

bool _onMap(String name) => find
    .descendant(of: find.byType(ListTile), matching: find.text(name))
    .evaluate()
    .isNotEmpty;

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('HOST đăng ký trạm → ADMIN duyệt → USER thấy trạm trên bản đồ', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(1280, 3000);
    addTearDown(tester.view.reset);
    final backend = _Backend();

    await _registerStation(tester, backend);
    expect(find.textContaining('Trạm #31 · Chờ duyệt'), findsOneWidget);

    // Trạm chờ duyệt chưa được đặt lịch: bản đồ USER mặc định ẩn nó.
    await _openAs(tester, backend, 'USER', '/map');
    expect(_onMap('ShareGrid Mỹ Khê'), isFalse);

    await _openAs(tester, backend, 'ADMIN', '/admin/review');
    expect(find.text('#31 · ShareGrid Mỹ Khê'), findsOneWidget);
    await tester.tap(find.text('Duyệt & kích hoạt'));
    await tester.pumpAndSettle();
    final dialog = find.byKey(const ValueKey('approve-station-dialog'));
    expect(dialog, findsOneWidget);
    expect(backend.stations[31]!['status'], 'PENDING');
    await tester.tap(
      find.descendant(of: dialog, matching: find.text('Duyệt & kích hoạt')),
    );
    await tester.pumpAndSettle();
    expect(backend.stations[31]!['status'], 'ACTIVE');
    expect(
      find.textContaining(
        'Trạm #31 · Đang hoạt động · Tái tối ưu · đã xếp hàng (job #9)',
      ),
      findsOneWidget,
    );
    // Bộ lọc Chờ duyệt không còn trạm vừa duyệt.
    expect(find.text('#31 · ShareGrid Mỹ Khê'), findsNothing);

    await _openAs(tester, backend, 'USER', '/map');
    expect(_onMap('ShareGrid Mỹ Khê'), isTrue);
  });

  testWidgets('ADMIN không thấy nút duyệt khi trạm thiếu tọa độ', (
    tester,
  ) async {
    final backend = _Backend()
      ..stations[40] = {
        'station_id': 40,
        'cluster_id': 1,
        'name': 'Trạm thiếu tọa độ',
        'address': '2 Lê Duẩn',
        'status': 'PENDING',
        'verified': false,
        'lat': null,
        'lng': null,
      };

    await _openAs(tester, backend, 'ADMIN', '/admin/review');

    expect(find.text('#40 · Trạm thiếu tọa độ'), findsOneWidget);
    expect(find.text('Cần đủ vĩ độ và kinh độ để duyệt.'), findsOneWidget);
    expect(find.text('Duyệt & kích hoạt'), findsNothing);
    expect(find.text('Từ chối'), findsOneWidget);
  });

  testWidgets('ADMIN thấy cảnh báo và không duyệt được trạm 0 kW, khác tỉnh', (
    tester,
  ) async {
    final backend = _Backend()
      ..stations[42] = {
        'station_id': 42,
        'cluster_id': 1,
        'name': 'Trạm Cần Thơ',
        'address': '1 Ninh Kiều',
        'status': 'PENDING',
        'verified': false,
        'lat': 10.03,
        'lng': 105.78,
        'review_warnings': [
          {
            'code': 'STATION_POWER_MISSING',
            'blocking': true,
            'message': 'Trạm chưa có trần công suất (0 kW).',
          },
          {
            'code': 'PROVINCE_MISMATCH',
            'blocking': false,
            'message': 'Trạm ở Cần Thơ nhưng cụm #1 thuộc Đà Nẵng.',
          },
        ],
      };

    await _openAs(tester, backend, 'ADMIN', '/admin/review');

    expect(find.text('Trạm chưa có trần công suất (0 kW).'), findsOneWidget);
    expect(
      find.text('Trạm ở Cần Thơ nhưng cụm #1 thuộc Đà Nẵng.'),
      findsOneWidget,
    );
    expect(find.text('Duyệt & kích hoạt'), findsNothing);
  });

  testWidgets('ADMIN bấm Để sau thì trạm vẫn chờ duyệt', (tester) async {
    final backend = _Backend()
      ..stations[43] = {
        'station_id': 43,
        'cluster_id': 1,
        'name': 'Trạm Hòa Khánh',
        'address': '3 Âu Cơ',
        'status': 'PENDING',
        'verified': false,
        'lat': 16.07,
        'lng': 108.15,
        'review_warnings': [
          {
            'code': 'STATION_CAP_OVER_CLUSTER',
            'blocking': false,
            'message': 'Trần trạm 600 kW lớn hơn trần cụm 500 kW.',
          },
        ],
      };

    await _openAs(tester, backend, 'ADMIN', '/admin/review');
    await tester.tap(find.text('Duyệt & kích hoạt'));
    await tester.pumpAndSettle();
    final dialog = find.byKey(const ValueKey('approve-station-dialog'));
    expect(
      find.descendant(
        of: dialog,
        matching: find.text('Trần trạm 600 kW lớn hơn trần cụm 500 kW.'),
      ),
      findsOneWidget,
    );
    await tester.tap(find.text('Để sau'));
    await tester.pumpAndSettle();

    expect(backend.stations[43]!['status'], 'PENDING');
  });

  testWidgets('ADMIN gỡ duyệt trạm đang chạy đưa trạm về Chờ duyệt', (
    tester,
  ) async {
    final backend = _Backend()
      ..stations[41] = {
        'station_id': 41,
        'cluster_id': 1,
        'name': 'Trạm đang chạy',
        'address': '3 Bạch Đằng',
        'status': 'ACTIVE',
        'verified': true,
        'lat': 16.07,
        'lng': 108.22,
      };

    await _openAs(tester, backend, 'ADMIN', '/admin/review');
    await tester.tap(find.text('Đang hoạt động'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Gỡ duyệt · chuyển về chờ duyệt'));
    await tester.pumpAndSettle();

    expect(backend.stations[41]!['verified'], isFalse);
    expect(find.textContaining('Trạm #41 · Chờ duyệt'), findsOneWidget);
  });
}
