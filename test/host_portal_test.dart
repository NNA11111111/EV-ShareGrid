import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// [reply] returns a JSON body (200) or a ready [http.Response].
ApiClient _host(Object? Function(http.Request) reply) => ApiClient(
  client: MockClient((request) async {
    final body = switch (request.url.path) {
      '/api/v1/auth/login' => {'access_token': 'fixture-token'},
      '/api/v1/auth/me' => {'user_id': 7, 'role': 'HOST'},
      _ => reply(request),
    };
    if (body is http.Response) return body;
    return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
  }),
);

http.Response _error(int status, String code, String message) =>
    http.Response.bytes(
      utf8.encode(
        jsonEncode({
          'detail': {
            'code': code,
            'message': message,
            'details': {},
            'suggestions': [],
          },
        }),
      ),
      status,
    );

Map<String, dynamic> _station({String status = 'ACTIVE'}) => {
  'station_id': 8,
  'cluster_id': 1,
  'name': 'Trạm thử',
  'address': '1 Bạch Đằng',
  'province': 'Đà Nẵng',
  'status': status,
  'verified': status == 'ACTIVE',
  'station_power_kw': 22,
  'supported_vehicle_type': 'CAR',
  'is_24h': false,
  'open_time': '06:00',
  'close_time': '22:00',
  'service_fee_vnd': 5000,
  'max_session_minutes': 360,
  'lat': 16.07,
  'lng': 108.22,
  'expected_back_at': null,
  'ports': [],
};

Future<void> _open(WidgetTester tester, ApiClient client, String path) async {
  await client.login(email: 'host@example.test', password: 'fixture');
  await tester.pumpWidget(EvShareGridApp(initialLocation: path, api: client));
  await tester.pumpAndSettle();
}

Future<void> _enter(WidgetTester tester, String label, String text) async {
  final field = find.widgetWithText(TextFormField, label);
  await tester.ensureVisible(field);
  await tester.enterText(field, text);
}

void main() {
  setUpAll(() => AppFonts.enabled = false);

  group('HOST sửa trạm', () {
    testWidgets('form điền sẵn từ danh sách và chỉ gửi trường đã đổi', (
      tester,
    ) async {
      Object? sent;
      final client = _host((request) {
        if (request.method == 'PATCH') {
          expect(request.url.path, '/api/v1/host/stations/8');
          sent = jsonDecode(request.body);
          return {
            ..._station(),
            'name': 'Trạm mới',
            'job_id': null,
            'reoptimize': null,
          };
        }
        return {
          'data': [_station()],
        };
      });
      await _open(tester, client, '/host/stations');

      await tester.tap(find.text('Sửa trạm'));
      await tester.pumpAndSettle();
      expect(find.widgetWithText(TextFormField, 'Trạm thử'), findsOneWidget);
      expect(find.widgetWithText(TextFormField, '06:00'), findsOneWidget);
      await _enter(tester, 'Tên trạm', 'Trạm mới');
      await _enter(tester, 'Phí dịch vụ (đ/phiên)', '8000');
      await tester.tap(find.text('Lưu'));
      await tester.pumpAndSettle();

      expect(sent, {'name': 'Trạm mới', 'service_fee_vnd': 8000});
      expect(
        find.textContaining('Trạm #8 · Đang hoạt động · Không cần tối ưu lại'),
        findsOneWidget,
      );
    });

    testWidgets('lỗi giờ mở cửa hiển thị message của máy chủ', (tester) async {
      final client = _host((request) {
        if (request.method == 'PATCH') {
          return _error(
            422,
            'STATION_HOURS_INVALID',
            'Giờ mở và giờ đóng cửa không được trùng nhau.',
          );
        }
        return {
          'data': [_station()],
        };
      });
      await _open(tester, client, '/host/stations');

      await tester.tap(find.text('Sửa trạm'));
      await tester.pumpAndSettle();
      await _enter(tester, 'Giờ đóng cửa (HH:MM)', '23:00');
      await tester.tap(find.text('Lưu'));
      await tester.pumpAndSettle();

      expect(
        find.textContaining('Giờ mở và giờ đóng cửa không được trùng nhau.'),
        findsOneWidget,
      );
    });
  });

  group('HOST bảo trì cả trạm', () {
    testWidgets('đưa trạm vào bảo trì kèm giờ dự kiến, báo request bị hủy', (
      tester,
    ) async {
      Map<String, dynamic>? sent;
      var station = _station();
      final client = _host((request) {
        if (request.method == 'PATCH') {
          expect(request.url.path, '/api/v1/host/stations/8/status');
          sent = jsonDecode(request.body) as Map<String, dynamic>;
          station = {
            ..._station(status: 'MAINTENANCE'),
            'expected_back_at': '2026-12-11T18:00:00+07:00',
          };
          return {
            ...station,
            'affected_request_ids': [31, 32],
            'job_id': 14,
          };
        }
        return {
          'data': [station],
        };
      });
      await _open(tester, client, '/host/stations');

      await tester.tap(find.text('Bảo trì cả trạm'));
      await tester.pumpAndSettle();
      expect(find.byType(AlertDialog), findsOneWidget);
      await tester.tap(find.text('Chưa rõ'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Sau 4 giờ').last);
      await tester.pumpAndSettle();
      await tester.tap(find.text('Xác nhận'));
      await tester.pumpAndSettle();

      expect(sent?['status'], 'MAINTENANCE');
      final delta = DateTime.parse(
        sent?['expected_back_at'] as String,
      ).difference(DateTime.now());
      expect(delta.inMinutes, inInclusiveRange(238, 241));
      expect(
        find.textContaining(
          'Trạm #8 · Bảo trì · 2 yêu cầu bị hủy · '
          'Tái tối ưu · đã xếp hàng (job #14)',
        ),
        findsOneWidget,
      );
      expect(
        find.textContaining('Dự kiến hoạt động lại 18:00 11/12/2026'),
        findsOneWidget,
      );
      expect(find.text('Mở lại trạm'), findsOneWidget);
    });

    testWidgets('mở lại trạm lỗi dựng lịch thì hiện message máy chủ', (
      tester,
    ) async {
      final client = _host((request) {
        if (request.method == 'PATCH') {
          expect(jsonDecode(request.body), {'status': 'ACTIVE'});
          return _error(
            409,
            'STATION_SNAPSHOT_INVALID',
            'Không dựng được dữ liệu lập lịch cho trạm.',
          );
        }
        return {
          'data': [_station(status: 'OFFLINE')],
        };
      });
      await _open(tester, client, '/host/stations');

      await tester.tap(find.text('Mở lại trạm'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Xác nhận'));
      await tester.pumpAndSettle();

      expect(
        find.textContaining('Không dựng được dữ liệu lập lịch cho trạm.'),
        findsOneWidget,
      );
    });
  });

  group('HOST báo cáo tháng', () {
    Map<String, dynamic> report() => {
      'station_id': 8,
      'station_name': 'Trạm thử',
      'month': '2026-11',
      'is_simulated': true,
      'simulated_note':
          'Mô phỏng: điện năng ước tính theo lịch đã commit, không có telemetry.',
      'requests': {
        'total': 4,
        'done': 2,
        'no_show': 1,
        'cancelled': 1,
        'failed': 0,
        'open': 0,
      },
      'energy': {
        'total_kwh': 9.0,
        'simulated_kwh': 9.0,
        'sessions': 2,
        'is_simulated': true,
      },
      'cost': {
        'scheduled_cost_vnd': 14580.0,
        'charge_now_cost_vnd': 27432.0,
        'savings_vnd': 12852.0,
        'requests_without_reference': 0,
        'method': 'So với sạc ngay khi đến.',
      },
      'peak': {
        'peak_kw': 11.0,
        'peak_slot_start': '2026-11-11T00:30:00+07:00',
        'station_power_kw': 22.0,
        'peak_pct_of_cap': 50.0,
        'slots_over_cap': 0,
        'source': 'SCHEDULE',
      },
      'on_time': {'on_time': 1, 'done': 2, 'rate': 0.5},
      'no_show': {'count': 1, 'rate': 0.25},
      'service_fee': {
        'service_fee_vnd': null,
        'note': 'Chưa tính: chưa chốt cách thu phí.',
      },
    };

    testWidgets('hiển thị số liệu có nhãn Mô phỏng và tải CSV', (tester) async {
      const csv = '﻿Chỉ số,Giá trị,Đơn vị,Ghi chú\r\nTrạm,8,,\r\n';
      final reportQueries = <Map<String, String>>[];
      final client = _host((request) {
        if (request.url.path == '/api/v1/host/reports/monthly') {
          reportQueries.add(request.url.queryParameters);
          if (request.url.queryParameters['format'] == 'csv') {
            return http.Response.bytes(utf8.encode(csv), 200);
          }
          return report();
        }
        expect(request.url.path, '/api/v1/host/stations');
        return {
          'data': [_station()],
        };
      });
      String? copied;
      tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
        SystemChannels.platform,
        (call) async {
          if (call.method == 'Clipboard.setData') {
            copied = (call.arguments as Map)['text'] as String;
          }
          return null;
        },
      );
      addTearDown(
        () => tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
          SystemChannels.platform,
          null,
        ),
      );
      await _open(tester, client, '/host/report?stationId=8&month=2026-11');

      expect(reportQueries.first, {'station_id': '8', 'month': '2026-11'});
      expect(find.textContaining('Mô phỏng'), findsWidgets);
      expect(find.text('9 kWh'), findsOneWidget);
      expect(find.text('12.852 đ'), findsOneWidget);
      expect(find.textContaining('11 kW theo lịch'), findsOneWidget);
      expect(find.text('50%'), findsOneWidget);
      expect(find.textContaining('Chưa tính'), findsOneWidget);

      await tester.tap(find.text('Tải CSV'));
      await tester.pumpAndSettle();

      expect(reportQueries.last, {
        'station_id': '8',
        'month': '2026-11',
        'format': 'csv',
      });
      expect(copied, csv);
      expect(find.textContaining('bao-cao-tram-8-2026-11.csv'), findsOneWidget);
    });

    testWidgets('biểu giá hở thì hiện message của máy chủ', (tester) async {
      final client = _host((request) {
        if (request.url.path == '/api/v1/host/reports/monthly') {
          return _error(
            409,
            'TARIFF_UNAVAILABLE',
            'Biểu giá của cụm chưa phủ kín 24 giờ.',
          );
        }
        return {
          'data': [_station()],
        };
      });
      await _open(tester, client, '/host/report?stationId=8&month=2026-11');

      expect(
        find.textContaining('Biểu giá của cụm chưa phủ kín 24 giờ.'),
        findsOneWidget,
      );
    });
  });
}
