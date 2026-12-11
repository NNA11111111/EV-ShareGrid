import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// [reply] returns a JSON body (200) or a ready [http.Response].
ApiClient _admin(Object? Function(http.Request) reply) => ApiClient(
  client: MockClient((request) async {
    final body = switch (request.url.path) {
      '/api/v1/auth/login' => {'access_token': 'fixture-token'},
      '/api/v1/auth/me' => {'user_id': 1, 'role': 'ADMIN'},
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

Future<void> _open(WidgetTester tester, ApiClient client, String path) async {
  await client.login(email: 'admin@example.test', password: 'fixture');
  await tester.pumpWidget(EvShareGridApp(initialLocation: path, api: client));
  await tester.pumpAndSettle();
}

Future<void> _enter(WidgetTester tester, String label, String text) async {
  final field = find.widgetWithText(TextFormField, label);
  await tester.ensureVisible(field);
  await tester.enterText(field, text);
}

Map<String, dynamic> _station(String status) => {
  'station_id': 12,
  'cluster_id': 1,
  'name': 'Trạm chờ',
  'address': '5 Trần Phú',
  'status': status,
  'verified': status == 'ACTIVE',
  'lat': 16.07,
  'lng': 108.22,
};

void main() {
  setUpAll(() => AppFonts.enabled = false);

  group('ADMIN tạo cụm', () {
    testWidgets('gửi tên, tỉnh, trần cụm và nhắc cấu hình biểu giá', (
      tester,
    ) async {
      Object? sent;
      final client = _admin((request) {
        if (request.method == 'POST') {
          expect(request.url.path, '/api/v1/admin/clusters');
          sent = jsonDecode(request.body);
          return {
            'cluster_id': 4,
            'name': 'Ngũ Hành Sơn',
            'province': 'Đà Nẵng',
            'status': 'ACTIVE',
            'grid_limit_kw': 300.0,
            'tariff_configured': false,
          };
        }
        return {'data': []};
      });
      await _open(tester, client, '/admin/clusters');

      await tester.tap(find.text('Tạo cụm'));
      await tester.pumpAndSettle();
      await _enter(tester, 'Tên cụm', 'Ngũ Hành Sơn');
      await _enter(tester, 'Trần công suất cụm (kW)', '300');
      await tester.tap(find.text('Gửi'));
      await tester.pumpAndSettle();

      expect(sent, {
        'name': 'Ngũ Hành Sơn',
        'province': 'Đà Nẵng',
        'grid_limit_kw': 300,
      });
      expect(
        find.textContaining(
          'Cụm #4 · Ngũ Hành Sơn · 300 kW · chưa có biểu giá',
        ),
        findsOneWidget,
      );
      expect(find.text('Cấu hình biểu giá'), findsOneWidget);
    });

    testWidgets('trùng tên cụm thì hiện message máy chủ', (tester) async {
      final client = _admin((request) {
        if (request.method == 'POST') {
          return _error(409, 'CLUSTER_NAME_TAKEN', 'Tên cụm đã tồn tại.');
        }
        return {'data': []};
      });
      await _open(tester, client, '/admin/clusters');

      await tester.tap(find.text('Tạo cụm'));
      await tester.pumpAndSettle();
      await _enter(tester, 'Tên cụm', 'Hải Châu');
      await _enter(tester, 'Trần công suất cụm (kW)', '500');
      await tester.tap(find.text('Gửi'));
      await tester.pumpAndSettle();

      expect(find.textContaining('Tên cụm đã tồn tại.'), findsOneWidget);
    });
  });

  group('ADMIN từ chối / khóa trạm', () {
    testWidgets('từ chối trạm chờ duyệt kèm lý do', (tester) async {
      Object? sent;
      final client = _admin((request) {
        if (request.method == 'PATCH') {
          expect(request.url.path, '/api/v1/admin/stations/12/reject');
          sent = jsonDecode(request.body);
          return {
            'station_id': 12,
            'status': 'REJECTED',
            'verified': false,
            'reason': 'Thiếu ảnh',
          };
        }
        expect(request.url.queryParameters['status'], 'PENDING');
        return {
          'data': [_station('PENDING')],
        };
      });
      await _open(tester, client, '/admin/review');

      await tester.tap(find.text('Từ chối'));
      await tester.pumpAndSettle();
      await _enter(tester, 'Lý do', 'Thiếu ảnh hiện trường');
      await tester.tap(find.text('Gửi'));
      await tester.pumpAndSettle();

      expect(sent, {'reason': 'Thiếu ảnh hiện trường'});
      expect(find.textContaining('Trạm #12 · Bị từ chối'), findsOneWidget);
    });

    testWidgets('khóa trạm đang chạy báo số request bị hủy', (tester) async {
      final client = _admin((request) {
        if (request.method == 'PATCH') {
          expect(request.url.path, '/api/v1/admin/stations/12/lock');
          return {
            'station_id': 12,
            'status': 'LOCKED',
            'verified': false,
            'affected_request_ids': [40],
            'job_id': 21,
          };
        }
        return {
          'data': [_station('ACTIVE')],
        };
      });
      await _open(tester, client, '/admin/review');
      await tester.tap(find.text('Đang hoạt động'));
      await tester.pumpAndSettle();

      await tester.tap(find.text('Khóa trạm'));
      await tester.pumpAndSettle();
      await _enter(tester, 'Lý do', 'Vi phạm an toàn');
      await tester.tap(find.text('Gửi'));
      await tester.pumpAndSettle();

      expect(
        find.textContaining(
          'Trạm #12 · Bị khóa · 1 yêu cầu bị hủy · '
          'Tái tối ưu · đã xếp hàng (job #21)',
        ),
        findsOneWidget,
      );
    });

    testWidgets('mở khóa trạm từ bộ lọc Tất cả', (tester) async {
      Object? sent;
      final client = _admin((request) {
        if (request.method == 'PATCH') {
          expect(request.url.path, '/api/v1/admin/stations/12/verify');
          sent = jsonDecode(request.body);
          return {'station_id': 12, 'status': 'ACTIVE', 'job_id': 22};
        }
        if (!request.url.queryParameters.containsKey('status')) {
          return {
            'data': [_station('LOCKED')],
          };
        }
        return {'data': []};
      });
      await _open(tester, client, '/admin/review');
      await tester.tap(find.text('Tất cả'));
      await tester.pumpAndSettle();

      await tester.tap(find.text('Mở khóa'));
      await tester.pumpAndSettle();

      expect(sent, {'verified': true});
      expect(find.textContaining('Trạm #12 · Đang hoạt động'), findsOneWidget);
    });

    testWidgets('trạm đã khóa thì hiện message máy chủ', (tester) async {
      final client = _admin((request) {
        if (request.method == 'PATCH') {
          return _error(409, 'STATION_ALREADY_LOCKED', 'Trạm đã bị khóa.');
        }
        return {
          'data': [_station('PENDING')],
        };
      });
      await _open(tester, client, '/admin/review');

      await tester.tap(find.text('Khóa trạm'));
      await tester.pumpAndSettle();
      await _enter(tester, 'Lý do', 'Trùng lặp');
      await tester.tap(find.text('Gửi'));
      await tester.pumpAndSettle();

      expect(find.textContaining('Trạm đã bị khóa.'), findsOneWidget);
    });
  });

  group('ADMIN Audit Log', () {
    Map<String, dynamic> row(int id) => {
      'audit_id': id,
      'created_at': '2026-12-10T17:05:00+07:00',
      'actor_user_id': 1,
      'actor_role': 'ADMIN',
      'actor_email': 'admin@sharegrid.vn',
      'actor_name': 'Quản trị',
      'action': 'STATION_LOCKED',
      'entity_type': 'charging_station',
      'entity_id': '12',
      'old_value': {'status': 'ACTIVE'},
      'new_value': {'status': 'LOCKED'},
    };

    testWidgets('lọc theo đối tượng và sang trang', (tester) async {
      final queries = <Map<String, String>>[];
      final client = _admin((request) {
        expect(request.url.path, '/api/v1/admin/audit-logs');
        queries.add(request.url.queryParameters);
        final offset = int.parse(request.url.queryParameters['offset']!);
        return {
          'count': 1,
          'total': 51,
          'limit': 50,
          'offset': offset,
          'data': [row(100 - offset)],
        };
      });
      await _open(tester, client, '/admin/audit');

      expect(queries.first, {'limit': '50', 'offset': '0'});
      expect(find.textContaining('Khóa trạm'), findsOneWidget);
      expect(find.textContaining('Trạm sạc #12'), findsOneWidget);
      expect(find.textContaining('Quản trị · ADMIN'), findsOneWidget);
      expect(find.textContaining('status: ACTIVE → LOCKED'), findsOneWidget);
      expect(find.text('1–50 / 51'), findsOneWidget);

      await tester.tap(find.text('Mọi đối tượng'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Trạm sạc').last);
      await tester.pumpAndSettle();
      expect(queries.last, {
        'limit': '50',
        'offset': '0',
        'entity_type': 'charging_station',
      });

      await tester.tap(find.text('Trang sau'));
      await tester.pumpAndSettle();
      expect(queries.last['offset'], '50');
      expect(find.text('51–51 / 51'), findsOneWidget);
    });

    testWidgets('lỗi máy chủ hiện message', (tester) async {
      final client = _admin(
        (request) => _error(
          503,
          'DATABASE_UNAVAILABLE',
          'Cơ sở dữ liệu tạm thời không phản hồi.',
        ),
      );
      await _open(tester, client, '/admin/audit');

      expect(
        find.textContaining('Cơ sở dữ liệu tạm thời không phản hồi.'),
        findsOneWidget,
      );
    });
  });
}
