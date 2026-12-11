import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

ApiClient _client(String role, Object? Function(http.Request) reply) =>
    ApiClient(
      client: MockClient((request) async {
        final body = switch (request.url.path) {
          '/api/v1/auth/login' => {'access_token': 'fixture-token'},
          '/api/v1/auth/me' => {'user_id': 7, 'role': role},
          _ => reply(request),
        };
        return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
      }),
    );

Future<void> _signIn(ApiClient client) =>
    client.login(email: 'test@example.test', password: 'fixture');

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('Host mở đúng cổng và hiển thị trạng thái tối ưu từ API', (
    tester,
  ) async {
    var status = 'ACTIVE';
    final client = _client('HOST', (request) {
      if (request.url.path == '/api/v1/host/ports/44/status') {
        expect(request.method, 'PATCH');
        expect(jsonDecode(request.body), {'status': 'OFFLINE'});
        status = 'OFFLINE';
        return {
          'port_id': 44,
          'status': status,
          'optimization_status': 'OPTIMAL',
        };
      }
      expect(request.url.path, '/api/v1/host/stations');
      return {
        'data': [
          {
            'station_id': 8,
            'name': 'Trạm thử',
            'status': 'ACTIVE',
            'ports': [
              {
                'port_id': 44,
                'port_code': 'P44',
                'status': status,
                'connector_type': 'CCS2',
              },
            ],
          },
        ],
      };
    });
    await _signIn(client);
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/host/stations', api: client),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Xem cổng'));
    await tester.pumpAndSettle();
    expect(find.text('#8 · Trạm thử'), findsOneWidget);
    await tester.tap(find.text('Ngừng cổng'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Xác nhận'));
    await tester.pumpAndSettle();
    expect(find.textContaining('Tái tối ưu · OPTIMAL'), findsOneWidget);
    expect(find.text('P44 · CCS2 · Ngừng hoạt động'), findsOneWidget);
    expect(find.text('Ngừng cổng'), findsNothing);
  });

  testWidgets('Host bật lại cổng bảo trì và thấy giờ dự kiến trước đó', (
    tester,
  ) async {
    var status = 'MAINTENANCE';
    String? backAt = '2026-12-10T15:30:00+07:00';
    final client = _client('HOST', (request) {
      if (request.url.path == '/api/v1/host/ports/44/status') {
        expect(request.method, 'PATCH');
        expect(jsonDecode(request.body), {'status': 'ACTIVE'});
        status = 'ACTIVE';
        backAt = null;
        return {
          'port_id': 44,
          'status': status,
          'expected_back_at': null,
          'optimization_status': 'FEASIBLE',
        };
      }
      expect(request.url.path, '/api/v1/host/stations');
      return {
        'data': [
          {
            'station_id': 8,
            'name': 'Trạm thử',
            'status': 'ACTIVE',
            'ports': [
              {
                'port_id': 44,
                'port_code': 'P44',
                'status': status,
                'connector_type': 'CCS2',
                'expected_back_at': backAt,
              },
            ],
          },
        ],
      };
    });
    await _signIn(client);
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/host/ports', api: client),
    );
    await tester.pumpAndSettle();
    expect(find.text('Dự kiến hoạt động lại 15:30 10/12/2026'), findsOneWidget);
    await tester.tap(find.text('Bật lại cổng'));
    await tester.pumpAndSettle();
    // Changing a port re-optimizes the whole cluster, so it asks first.
    expect(status, 'MAINTENANCE');
    expect(find.byType(AlertDialog), findsOneWidget);
    await tester.tap(find.text('Xác nhận'));
    await tester.pumpAndSettle();
    expect(find.textContaining('Tái tối ưu · FEASIBLE'), findsOneWidget);
    expect(find.text('P44 · CCS2 · Hoạt động'), findsOneWidget);
    expect(find.text('Bật lại cổng'), findsNothing);
    expect(find.textContaining('Dự kiến hoạt động lại'), findsNothing);
  });

  testWidgets('Host đăng ký trạm đủ trường với cụm chọn từ /clusters', (
    tester,
  ) async {
    Object? created;
    final client = _client('HOST', (request) {
      switch ((request.method, request.url.path)) {
        case ('GET', '/api/v1/clusters'):
          return {
            'count': 2,
            'data': [
              {'cluster_id': 1, 'name': 'Hải Châu – Trung tâm'},
              {'cluster_id': 2, 'name': 'Sơn Trà – Ven biển'},
            ],
          };
        case ('POST', '/api/v1/host/stations'):
          created = jsonDecode(request.body);
          return {'station_id': 31, 'status': 'PENDING', 'verified': false};
        case ('GET', '/api/v1/host/stations'):
          return {'data': []};
      }
      throw StateError('Unexpected ${request.method} ${request.url.path}');
    });
    await _signIn(client);
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/host/stations', api: client),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Đăng ký trạm mới'));
    await tester.pumpAndSettle();

    Future<void> enter(String label, String text) async {
      final field = find.widgetWithText(TextFormField, label);
      await tester.ensureVisible(field);
      await tester.enterText(field, text);
    }

    Future<void> choose(String current, String option) async {
      await tester.ensureVisible(find.text(current).last);
      await tester.tap(find.text(current).last);
      await tester.pumpAndSettle();
      await tester.tap(find.text(option).last);
      await tester.pumpAndSettle();
    }

    await choose('Hải Châu – Trung tâm', 'Sơn Trà – Ven biển');
    await enter('Tên trạm', 'ShareGrid Mỹ Khê');
    await enter('Địa chỉ', '1 Võ Nguyên Giáp');
    await choose('Mọi loại xe', 'Ô tô');
    await tester.ensureVisible(find.text('Mở cửa 24 giờ'));
    await tester.tap(find.text('Mở cửa 24 giờ'));
    await tester.pumpAndSettle();
    await enter('Giờ mở cửa (HH:MM)', '06:00');
    await enter('Giờ đóng cửa (HH:MM)', '22:30');
    await enter('Trần công suất trạm (kW)', '22');
    await enter('Phí dịch vụ (đ/phiên)', '5000');
    await enter('Vĩ độ · cần khi duyệt trạm', '16.07');
    await enter('Kinh độ · cần khi duyệt trạm', '108.25');
    await tester.tap(find.text('Gửi'));
    await tester.pumpAndSettle();

    expect(created, {
      'cluster_id': 2,
      'name': 'ShareGrid Mỹ Khê',
      'address': '1 Võ Nguyên Giáp',
      'province': 'Đà Nẵng',
      'supported_vehicle_type': 'CAR',
      'is_24h': false,
      'open_time': '06:00',
      'close_time': '22:30',
      'station_power_kw': 22,
      'service_fee_vnd': 5000,
      'lat': 16.07,
      'lng': 108.25,
    });
    expect(find.textContaining('Trạm #31 · Chờ duyệt'), findsOneWidget);
  });

  testWidgets('Host đưa cổng vào bảo trì kèm giờ dự kiến hoạt động lại', (
    tester,
  ) async {
    Map<String, dynamic>? sent;
    final client = _client('HOST', (request) {
      if (request.url.path == '/api/v1/host/ports/44/status') {
        sent = jsonDecode(request.body) as Map<String, dynamic>;
        return {'port_id': 44, 'status': 'MAINTENANCE', 'job_id': 13};
      }
      return {
        'data': [
          {
            'station_id': 8,
            'name': 'Trạm thử',
            'status': 'ACTIVE',
            'ports': [
              {
                'port_id': 44,
                'port_code': 'P44',
                'status': 'ACTIVE',
                'connector_type': 'CCS2',
              },
            ],
          },
        ],
      };
    });
    await _signIn(client);
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/host/ports', api: client),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Đưa vào bảo trì'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Chưa rõ'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Sau 2 giờ').last);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Xác nhận'));
    await tester.pumpAndSettle();

    expect(sent?['status'], 'MAINTENANCE');
    final backAt = sent?['expected_back_at'] as String;
    expect(backAt, endsWith('+07:00'));
    final delta = DateTime.parse(backAt).difference(DateTime.now());
    expect(delta.inMinutes, inInclusiveRange(118, 121));
    expect(find.textContaining('Tái tối ưu · đã xếp hàng (job #13)'), findsOne);
  });

  testWidgets('Admin gửi công suất mới và hiển thị trạng thái tái tối ưu', (
    tester,
  ) async {
    var limit = 250.0;
    final client = _client('ADMIN', (request) {
      if (request.method == 'PATCH') {
        expect(request.url.path, '/api/v1/admin/clusters/8');
        limit = (jsonDecode(request.body)['grid_limit_kw'] as num).toDouble();
        return {
          'cluster_id': 8,
          'grid_limit_kw': limit,
          'optimization_status': 'FEASIBLE',
        };
      }
      expect(request.url.path, '/api/v1/admin/clusters');
      return {
        'data': [
          {
            'cluster_id': 8,
            'name': 'Cụm thử',
            'status': 'ACTIVE',
            'grid_limit_kw': limit,
          },
        ],
      };
    });
    await _signIn(client);
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/admin/clusters', api: client),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Chỉnh công suất'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextFormField), '230');
    await tester.tap(find.text('Gửi'));
    await tester.pumpAndSettle();
    expect(limit, 230);
    expect(find.textContaining('Tái tối ưu · FEASIBLE'), findsOneWidget);
  });

  testWidgets('Admin thấy mô hình thực tế và cảnh báo fallback', (
    tester,
  ) async {
    final client = _client('ADMIN', (request) {
      if (request.method == 'POST') {
        expect(request.url.path, '/api/v1/admin/forecast');
        expect(jsonDecode(request.body)['cluster_id'], 8);
        return {
          'cluster_id': '8',
          'model': 'HOURLY_MEAN',
          'data_label': 'REAL',
          'metrics': {'mae': 0.5, 'rmse': 0.75},
          'warnings': ['Dưới 14 ngày quan sát.'],
          'predictions': [
            {'hour_start': '2026-11-21T08:00:00+07:00', 'pred_arrivals': 2},
          ],
        };
      }
      expect(request.url.path, '/api/v1/admin/clusters');
      return {
        'data': [
          {'cluster_id': 8, 'name': 'Cụm thử'},
        ],
      };
    });
    await _signIn(client);
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/admin/forecast', api: client),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Chạy dự báo AI'));
    await tester.pumpAndSettle();
    expect(find.textContaining('Mô hình thực tế HOURLY_MEAN'), findsOneWidget);
    expect(find.text('Dưới 14 ngày quan sát.'), findsOneWidget);
    expect(find.text('2 lượt'), findsOneWidget);
    expect(
      find.text('Nhãn: Dự báo · từ lượt check-in thực tế'),
      findsOneWidget,
    );
    expect(find.text('MAE 0,50 · RMSE 0,75 lượt/giờ'), findsOneWidget);
  });

  testWidgets('Admin huấn luyện lại mô hình và xem MAE/RMSE từng model', (
    tester,
  ) async {
    final client = _client('ADMIN', (request) {
      if (request.method == 'POST') {
        expect(request.url.path, '/api/v1/admin/forecast/train');
        expect(jsonDecode(request.body)['cluster_id'], 8);
        return {
          'cluster_id': '8',
          'trained_hours': 360,
          'best_model': 'RANDOM_FOREST',
          'data_label': 'SIMULATED',
          'results': [
            {
              'requested_model': 'HOURLY_MEAN',
              'model': 'HOURLY_MEAN',
              'metrics': {'mae': 0.8, 'rmse': 1.1},
            },
            {
              'requested_model': 'RANDOM_FOREST',
              'model': 'RANDOM_FOREST',
              'metrics': {'mae': 0.6, 'rmse': 0.9},
            },
          ],
        };
      }
      return {
        'data': [
          {'cluster_id': 8, 'name': 'Cụm thử'},
        ],
      };
    });
    await _signIn(client);
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/admin/forecast', api: client),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Huấn luyện lại mô hình'));
    await tester.pumpAndSettle();
    expect(
      find.textContaining(
        'Đã huấn luyện 360 giờ lịch sử · Tốt nhất RANDOM_FOREST',
      ),
      findsOneWidget,
    );
    expect(find.text('Nhãn: Dự báo · dữ liệu Mô phỏng'), findsOneWidget);
    expect(find.text('MAE 0,60 · RMSE 0,90 lượt/giờ'), findsOneWidget);
  });
}
