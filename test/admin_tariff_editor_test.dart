import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

const _evn = [
  ('MON_SAT', 'OFF_PEAK', '00:00', '06:00', 1620),
  ('MON_SAT', 'NORMAL', '06:00', '17:30', 2700),
  ('MON_SAT', 'PEAK', '17:30', '22:30', 4212),
  ('MON_SAT', 'NORMAL', '22:30', '24:00', 2700),
  ('SUNDAY', 'OFF_PEAK', '00:00', '06:00', 1620),
  ('SUNDAY', 'NORMAL', '06:00', '24:00', 2700),
];

List<Map<String, dynamic>> _rows(
  List<(String, String, String, String, num)> windows,
) => [
  for (final (day, band, start, end, price) in windows)
    {
      'day_type': day,
      'band': band,
      'start_time': start,
      'end_time': end,
      'price_vnd_kwh': price,
    },
];

int _minutes(String clock) {
  final [h, m] = clock.split(':').map(int.parse).toList();
  return h * 60 + m;
}

/// A tiny in-memory backend: PUT replaces cluster 8's tariffs, and
/// `GET /tariffs` (what Home reads) is derived from the stored MON_SAT rows.
class _FakeBackend {
  List<Map<String, dynamic>> tariffs = _rows(_evn);
  final puts = <http.Request>[];
  http.Response? putReply;

  Map<String, dynamic> _tariffsBody() => {
    'data': [
      for (var hour = 0; hour < 24; hour++)
        () {
          final at = hour * 60 + 30;
          final row = tariffs.firstWhere(
            (row) =>
                row['day_type'] == 'MON_SAT' &&
                _minutes(row['start_time']) <= at &&
                at < _minutes(row['end_time']),
          );
          return {
            'hour': hour,
            'tariff_tier': row['band'],
            'vnd_per_kwh': row['price_vnd_kwh'],
          };
        }(),
    ],
  };

  ApiClient client(String role) => ApiClient(
    client: MockClient((request) async {
      final path = request.url.path;
      if (request.method == 'PUT') {
        expect(path, '/api/v1/admin/clusters/8/tariffs');
        puts.add(request);
        if (putReply case final reply?) return reply;
        final body = jsonDecode(request.body) as Map<String, dynamic>;
        tariffs = (body['tariffs'] as List).cast<Map<String, dynamic>>();
        return _json({
          'cluster_id': 8,
          'count': tariffs.length,
          'valid_from': body['valid_from'],
          'optimization_status': 'FEASIBLE',
        });
      }
      return _json(switch (path) {
        '/api/v1/auth/login' => {'access_token': 'fixture-token'},
        '/api/v1/auth/me' => {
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
        },
        '/api/v1/admin/clusters' => {
          'data': [
            {
              'cluster_id': 8,
              'name': 'Cụm thử',
              'status': 'ACTIVE',
              'tariffs': tariffs,
            },
          ],
        },
        '/api/v1/tariffs' => _tariffsBody(),
        _ => {'data': []},
      });
    }),
  );
}

http.Response _json(Object body, [int status = 200]) =>
    http.Response.bytes(utf8.encode(jsonEncode(body)), status);

Future<void> _openEditor(WidgetTester tester, _FakeBackend backend) async {
  tester.view.physicalSize = const Size(1400, 3200);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  final admin = backend.client('ADMIN');
  await admin.login(email: 'admin@example.test', password: 'fixture');
  await tester.pumpWidget(
    EvShareGridApp(initialLocation: '/admin/tariff', api: admin),
  );
  await tester.pumpAndSettle();
}

Finder _field(String day, int index, String name) =>
    find.byKey(ValueKey('tariff-$day-$index-$name'));

Future<void> _save(WidgetTester tester) async {
  await tester.tap(find.text('Lưu biểu giá'));
  await tester.pumpAndSettle();
}

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('khung hở bị chặn trước khi gọi PUT', (tester) async {
    final backend = _FakeBackend();
    await _openEditor(tester, backend);

    await tester.enterText(_field('MON_SAT', 0, 'end'), '05:00');
    await _save(tester);

    expect(
      find.textContaining('MON_SAT: biểu giá bị hở tại 05:00'),
      findsOneWidget,
    );
    expect(backend.puts, isEmpty);
  });

  testWidgets('khung chồng bị chặn trước khi gọi PUT', (tester) async {
    final backend = _FakeBackend();
    await _openEditor(tester, backend);

    await tester.tap(find.textContaining('Chủ nhật'));
    await tester.pumpAndSettle();
    await tester.enterText(_field('SUNDAY', 0, 'end'), '07:00');
    await _save(tester);

    expect(
      find.textContaining('SUNDAY: biểu giá bị chồng tại 07:00'),
      findsOneWidget,
    );
    expect(backend.puts, isEmpty);
  });

  testWidgets('lưu hợp lệ gọi PUT với đủ khung và ngày hiệu lực', (
    tester,
  ) async {
    final backend = _FakeBackend();
    await _openEditor(tester, backend);

    await tester.enterText(_field('MON_SAT', 2, 'price'), '5000');
    await tester.enterText(
      find.byKey(const ValueKey('tariff-valid-from')),
      '2030-01-01',
    );
    await _save(tester);

    expect(backend.puts, hasLength(1));
    expect(jsonDecode(backend.puts.single.body), {
      'valid_from': '2030-01-01',
      'tariffs': _rows([
        ('MON_SAT', 'OFF_PEAK', '00:00', '06:00', 1620),
        ('MON_SAT', 'NORMAL', '06:00', '17:30', 2700),
        ('MON_SAT', 'PEAK', '17:30', '22:30', 5000),
        ('MON_SAT', 'NORMAL', '22:30', '24:00', 2700),
        ('SUNDAY', 'OFF_PEAK', '00:00', '06:00', 1620),
        ('SUNDAY', 'NORMAL', '06:00', '24:00', 2700),
      ]),
    });
    expect(find.textContaining('Tái tối ưu · FEASIBLE'), findsOneWidget);
  });

  testWidgets('thêm khung ngày lễ rồi lưu: khung mới có trong payload', (
    tester,
  ) async {
    final backend = _FakeBackend();
    await _openEditor(tester, backend);

    await tester.tap(find.textContaining('Ngày lễ'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Thêm khung'));
    await tester.pumpAndSettle();
    await tester.enterText(_field('HOLIDAY', 0, 'price'), '1500');
    await _save(tester);

    final sent = (jsonDecode(backend.puts.single.body)['tariffs'] as List)
        .where((row) => row['day_type'] == 'HOLIDAY')
        .toList();
    expect(sent, [
      {
        'day_type': 'HOLIDAY',
        'band': 'NORMAL',
        'start_time': '00:00',
        'end_time': '24:00',
        'price_vnd_kwh': 1500,
      },
    ]);
  });

  testWidgets('lỗi kiểm tra từ API hiện thông báo tiếng Việt', (tester) async {
    final backend = _FakeBackend()
      ..putReply = _json({
        'detail': {
          'code': 'TARIFF_INVALID',
          'message':
              'Biểu giá không hợp lệ: Ngày hiệu lực không được ở quá khứ',
          'details': {
            'errors': ['Ngày hiệu lực không được ở quá khứ'],
          },
          'suggestions': [],
        },
      }, 422);
    await _openEditor(tester, backend);

    await _save(tester);

    expect(backend.puts, hasLength(1));
    expect(
      find.text(
        'Biểu giá không hợp lệ: Ngày hiệu lực không được ở quá khứ (HTTP 422)',
      ),
      findsOneWidget,
    );
  });

  testWidgets('sau khi ADMIN lưu, trang chủ USER hiện giá mới', (tester) async {
    final backend = _FakeBackend();
    await _openEditor(tester, backend);
    await tester.enterText(_field('MON_SAT', 2, 'price'), '5000');
    await _save(tester);
    expect(backend.puts, hasLength(1));

    final user = backend.client('USER');
    await user.login(email: 'user@example.test', password: 'fixture');
    await tester.pumpWidget(
      EvShareGridApp(key: UniqueKey(), initialLocation: '/home', api: user),
    );
    await tester.pumpAndSettle();

    expect(find.text('Cao điểm: 5.000 đ/kWh'), findsOneWidget);
  });

  testWidgets('rời màn Biểu giá khi chưa lưu thì hỏi lại', (tester) async {
    final backend = _FakeBackend();
    await _openEditor(tester, backend);

    await tester.enterText(_field('MON_SAT', 0, 'price'), '1700');
    await tester.pumpAndSettle();
    await tester.tap(find.text('Duyệt trạm').first);
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('tariff-unsaved-dialog')), findsOneWidget);
    await tester.tap(find.text('Ở lại'));
    await tester.pumpAndSettle();
    expect(find.text('Lưu biểu giá'), findsOneWidget);

    await tester.tap(find.text('Duyệt trạm').first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Bỏ thay đổi'));
    await tester.pumpAndSettle();
    expect(find.text('Lưu biểu giá'), findsNothing);
  });

  testWidgets('rời màn Biểu giá khi không đổi gì thì không hỏi', (
    tester,
  ) async {
    final backend = _FakeBackend();
    await _openEditor(tester, backend);

    await tester.tap(find.text('Duyệt trạm').first);
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('tariff-unsaved-dialog')), findsNothing);
    expect(find.text('Lưu biểu giá'), findsNothing);
  });
}
