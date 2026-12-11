import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/screens/user/schedule_result_screen.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// Phản hồi giả: `(status, body)`.
typedef _Reply = (int, Object);

/// Backend giả cho luồng đặt lịch 202 + `GET /jobs/{id}` (ticket 10, 13, 25).
class _Backend {
  _Backend({
    List<_Reply>? bookingReplies,
    List<_Reply>? jobReplies,
    this.vehicles = const [_car],
  }) : bookingReplies = bookingReplies ?? [],
       jobReplies = jobReplies ?? [];

  static const _car = {
    'vehicle_id': 9,
    'is_default': true,
    'nickname': 'Xe đi làm',
    'plate_number': '43A-123.45',
    'brand': 'VinFast',
    'model_name': 'VF 5 Plus',
    'connector_type': 'CCS2',
    'battery_kwh': 37.23,
    'max_kw': 50.0,
    'default_soc_target': 80,
  };

  static const motorbike = {
    'vehicle_id': 20,
    'is_default': true,
    'nickname': 'Xe máy đi học',
    'plate_number': '43-B1 123.45',
    'brand': 'VinFast',
    'model_name': 'Feliz S',
    'vehicle_type': 'MOTORBIKE',
    'connector_type': 'AC_HOME',
    'battery_kwh': 3.5,
    'max_kw': 1.2,
    'default_soc_target': 100,
  };

  /// Xe của tài khoản trong `GET /auth/me`.
  final List<Map<String, Object>> vehicles;

  /// Lần lượt trả cho mỗi `POST /requests`; hết thì lặp lại phần tử cuối.
  final List<_Reply> bookingReplies;

  /// Lần lượt trả cho mỗi `GET /jobs/12`; hết thì lặp lại phần tử cuối.
  final List<_Reply> jobReplies;
  final bookings = <Map<String, dynamic>>[];
  final paths = <String>[];
  var _jobPolls = 0;

  static const accepted = (
    202,
    {'request_id': 31, 'job_id': 12, 'status': 'QUEUED'},
  );

  late final api = ApiClient(
    client: MockClient((request) async {
      final path = request.url.path;
      paths.add('${request.method} $path');
      final _Reply reply = switch ((request.method, path)) {
        ('POST', '/api/v1/auth/login') => (
          200,
          {'access_token': 'fixture-token'},
        ),
        ('GET', '/api/v1/auth/me') => (
          200,
          {'user_id': 3, 'role': 'USER', 'vehicles': vehicles},
        ),
        ('GET', '/api/v1/stations') => (
          200,
          {
            'data': [
              {
                'station_id': 10,
                'cluster_id': 1,
                'name': 'ShareGrid Bạch Đằng',
                'status': 'ACTIVE',
              },
              {
                'station_id': 11,
                'cluster_id': 1,
                'name': 'ShareGrid Nguyễn Văn Linh',
                'status': 'ACTIVE',
              },
            ],
          },
        ),
        ('GET', '/api/v1/stations/10' || '/api/v1/stations/11') => (
          200,
          {
            'data': {
              'station_id': int.parse(path.split('/').last),
              'is_24h': true,
              'ports': [
                {
                  'port_id': 1,
                  'port_code': 'P1',
                  'connector_type': 'CCS2',
                  'status': 'ACTIVE',
                },
                {
                  'port_id': 2,
                  'port_code': 'P2',
                  'connector_type': 'AC_HOME',
                  'status': 'ACTIVE',
                },
              ],
            },
          },
        ),
        ('POST', '/api/v1/requests') => () {
          bookings.add(jsonDecode(request.body) as Map<String, dynamic>);
          return _next(bookingReplies, bookings.length - 1);
        }(),
        ('GET', '/api/v1/jobs/12') => _next(jobReplies, _jobPolls++),
        ('GET', '/api/v1/requests/31/schedule') => (
          200,
          {'request_id': 31, 'status': 'SCHEDULED', 'slots': <Object>[]},
        ),
        _ => (200, {'data': <Object>[]}),
      };
      return http.Response.bytes(
        utf8.encode(jsonEncode(reply.$2)),
        reply.$1,
        headers: {'content-type': 'application/json'},
      );
    }),
  );

  static _Reply _next(List<_Reply> replies, int index) =>
      replies[index < replies.length ? index : replies.length - 1];
}

Map<String, dynamic> _job(String status, {Object? error, Object? retryAt}) => {
  'job_id': 12,
  'current_job_id': 12,
  'cluster_id': 1,
  'status': status,
  'request_id': 31,
  'requests': [
    {
      'request_id': 31,
      'status': status == 'COMPLETED' ? 'SCHEDULED' : 'PENDING',
    },
  ],
  'version': status == 'COMPLETED' ? 7 : null,
  'error': error,
  'retry_at': retryAt,
};

/// ISO 8601 có `+07:00` như backend trả.
String _vietnamIso(DateTime instant) {
  final local = instant.toUtc().add(const Duration(hours: 7));
  String two(int value) => value.toString().padLeft(2, '0');
  return '${local.year}-${two(local.month)}-${two(local.day)}'
      'T${two(local.hour)}:${two(local.minute)}:00+07:00';
}

Future<_Backend> _openBooking(
  WidgetTester tester,
  _Backend backend, {
  String location = '/booking',
}) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = const Size(430, 2400);
  addTearDown(tester.view.reset);
  await backend.api.login(email: 'user@example.test', password: 'fixture');
  await tester.pumpWidget(
    EvShareGridApp(initialLocation: location, api: backend.api),
  );
  await tester.pumpAndSettle();
  return backend;
}

Finder get _sendButton => find.text('Gửi yêu cầu & Xếp lịch');

Future<_Backend> _openQuick(WidgetTester tester, _Backend backend) =>
    _openBooking(tester, backend, location: '/booking?stationId=10&mode=quick');

/// Trên form 1 bước đã mở: rời sau 4 giờ, cần 90%, gửi; trả payload
/// `POST /requests`.
Future<Map<String, dynamic>> _sendQuick(
  WidgetTester tester,
  _Backend backend,
) async {
  await tester.tap(find.byKey(const ValueKey('quick-leave-4')));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const ValueKey('quick-target-90')));
  await tester.pumpAndSettle();
  final sentAfter = DateTime.now().toUtc();
  await tester.tap(_sendButton);
  await tester.pump();
  await tester.pump();
  expect(backend.bookings, hasLength(1));
  expect(find.text('Đang tối ưu lịch'), findsOneWidget);
  final body = backend.bookings.single;
  final arrival = DateTime.parse(body['arrival_time'] as String);
  final departure = DateTime.parse(body['departure_time'] as String);
  // Cắm từ slot 15 phút kế tiếp, rời sau đúng 4 giờ.
  expect(arrival.minute % 15, 0);
  expect(arrival.isAfter(sentAfter), isTrue);
  expect(
    arrival.difference(sentAfter),
    lessThanOrEqualTo(const Duration(minutes: 15)),
  );
  expect(departure.difference(arrival), const Duration(hours: 4));
  return body;
}

void main() {
  setUpAll(() => AppFonts.enabled = false);

  group('luồng 1 bước "rời lúc mấy giờ, cần bao nhiêu %"', () {
    testWidgets('ô tô: gửi payload đúng qua cùng đường gửi và polling', (
      tester,
    ) async {
      final backend = _Backend(
        bookingReplies: [_Backend.accepted],
        jobReplies: [(200, _job('QUEUED'))],
      );
      await _openQuick(tester, backend);
      final body = await _sendQuick(tester, backend);

      expect(body['user_id'], 3);
      expect(body['vehicle_id'], 9);
      expect(body['station_id'], 10);
      expect(body['soc_target'], 90);
      expect(body['soc_now'], 30);
      expect(body['idempotency_key'], isNotEmpty);
    });

    testWidgets('xe máy: dùng xe máy mặc định, nhãn ước tính', (tester) async {
      final backend = _Backend(
        bookingReplies: [_Backend.accepted],
        jobReplies: [(200, _job('QUEUED'))],
        vehicles: [_Backend.motorbike],
      );
      await _openQuick(tester, backend);
      expect(find.text('Xe máy'), findsWidgets);
      expect(find.textContaining('ước tính'), findsWidgets);

      final body = await _sendQuick(tester, backend);
      expect(body['vehicle_id'], 20);
      expect(body['station_id'], 10);
      expect(body['soc_target'], 90);
    });
  });

  testWidgets('bấm gửi lại sau lỗi máy chủ dùng cùng idempotency_key', (
    tester,
  ) async {
    final backend = await _openBooking(
      tester,
      _Backend(
        bookingReplies: [
          (
            503,
            {
              'detail': {
                'code': 'DATABASE_UNAVAILABLE',
                'message': 'Không kết nối được cơ sở dữ liệu',
              },
            },
          ),
          _Backend.accepted,
        ],
        jobReplies: [(200, _job('QUEUED'))],
      ),
    );

    await tester.tap(_sendButton);
    await tester.pumpAndSettle();
    expect(find.text('Không kết nối được cơ sở dữ liệu'), findsWidgets);

    await tester.tap(_sendButton);
    await tester.pump();
    await tester.pump();

    expect(backend.bookings, hasLength(2));
    final firstKey = backend.bookings[0]['idempotency_key'] as String;
    expect(firstKey, isNotEmpty);
    expect(backend.bookings[1]['idempotency_key'], firstKey);
  });

  testWidgets('202 → màn Đang tối ưu polling GET /jobs tới khi có lịch', (
    tester,
  ) async {
    final backend = await _openBooking(
      tester,
      _Backend(
        bookingReplies: [_Backend.accepted],
        jobReplies: [
          (200, _job('QUEUED')),
          (
            503,
            {
              'detail': {
                'code': 'DATABASE_UNAVAILABLE',
                'message': 'Không đọc được trạng thái job',
              },
            },
          ),
          (200, _job('RUNNING')),
          (200, _job('COMPLETED')),
        ],
      ),
    );

    await tester.tap(_sendButton);
    await tester.pump();
    await tester.pump();
    expect(find.text('Đang tối ưu lịch'), findsOneWidget);
    expect(find.byType(ScheduleResultScreen), findsNothing);

    for (
      var i = 0;
      i < 8 && find.byType(ScheduleResultScreen).evaluate().isEmpty;
      i++
    ) {
      await tester.pump(const Duration(seconds: 1));
      await tester.pump();
    }
    await tester.pumpAndSettle();

    final polls = backend.paths.where((path) => path == 'GET /api/v1/jobs/12');
    expect(polls, hasLength(4));
    expect(find.byType(ScheduleResultScreen), findsOneWidget);
    expect(backend.paths, contains('GET /api/v1/requests/31/schedule'));
  });

  testWidgets('job FAILED hết lượt thử: dừng polling, hiện lỗi của máy chủ', (
    tester,
  ) async {
    final backend = await _openBooking(
      tester,
      _Backend(
        bookingReplies: [_Backend.accepted],
        jobReplies: [
          (
            200,
            _job(
              'FAILED',
              error: {
                'code': 'AI_UNAVAILABLE',
                'message': 'Bộ lập lịch tạm thời không phản hồi',
              },
            ),
          ),
        ],
      ),
    );

    await tester.tap(_sendButton);
    await tester.pump();
    await tester.pump();
    await tester.pump(const Duration(seconds: 10));
    await tester.pumpAndSettle();

    expect(
      backend.paths.where((path) => path == 'GET /api/v1/jobs/12'),
      hasLength(1),
    );
    expect(
      find.textContaining('Bộ lập lịch tạm thời không phản hồi'),
      findsOneWidget,
    );
    expect(find.byType(ScheduleResultScreen), findsNothing);
  });

  group('422 có gợi ý', () {
    final now = DateTime.now().toUtc();
    final arrival = DateTime.utc(
      now.year,
      now.month,
      now.day,
      now.hour,
    ).add(const Duration(hours: 3));
    final departure = arrival.add(const Duration(hours: 1));
    final rejected = (
      422,
      {
        'detail': {
          'code': 'OUTSIDE_OPENING_HOURS',
          'message':
              'Trạm chỉ mở cửa 06:00–22:00, khung giờ đã chọn nằm ngoài.',
          'details': {
            'is_24h': false,
            'open_time': '06:00',
            'close_time': '22:00',
          },
          'suggestions': [
            {
              'type': 'TIME_WINDOW',
              'station_id': 10,
              'arrival_time': _vietnamIso(arrival),
              'departure_time': _vietnamIso(departure),
            },
            {
              'type': 'STATION',
              'station_id': 11,
              'cluster_id': 1,
              'name': 'ShareGrid Nguyễn Văn Linh',
              'address': 'Nguyễn Văn Linh, Hải Châu',
              'distance_km': 1.8,
              'connector_type': 'CCS2',
              'compatible_ports': 2,
            },
          ],
        },
      },
    );

    testWidgets('chọn khung giờ gợi ý điền lại giờ và gửi bằng khóa mới', (
      tester,
    ) async {
      final backend = await _openBooking(
        tester,
        _Backend(
          bookingReplies: [rejected, _Backend.accepted],
          jobReplies: [(200, _job('QUEUED'))],
        ),
      );

      await tester.tap(_sendButton);
      await tester.pumpAndSettle();
      expect(
        find.text('Trạm chỉ mở cửa 06:00–22:00, khung giờ đã chọn nằm ngoài.'),
        findsOneWidget,
      );

      await tester.tap(find.textContaining('Dùng khung giờ'));
      await tester.pumpAndSettle();
      await tester.tap(_sendButton);
      await tester.pump();
      await tester.pump();

      expect(backend.bookings, hasLength(2));
      final resent = backend.bookings[1];
      expect(DateTime.parse(resent['arrival_time'] as String), arrival);
      expect(DateTime.parse(resent['departure_time'] as String), departure);
      expect(resent['station_id'], 10);
      expect(
        resent['idempotency_key'],
        isNot(backend.bookings[0]['idempotency_key']),
      );
    });

    testWidgets('chọn trạm gợi ý đổi trạm, giữ nguyên giờ', (tester) async {
      final backend = await _openBooking(
        tester,
        _Backend(
          bookingReplies: [rejected, _Backend.accepted],
          jobReplies: [(200, _job('QUEUED'))],
        ),
      );

      await tester.tap(_sendButton);
      await tester.pumpAndSettle();
      await tester.tap(
        find.textContaining('ShareGrid Nguyễn Văn Linh · 1,8 km'),
      );
      await tester.pumpAndSettle();
      expect(find.text('ShareGrid Nguyễn Văn Linh'), findsOneWidget);
      expect(
        find.text('Trạm chỉ mở cửa 06:00–22:00, khung giờ đã chọn nằm ngoài.'),
        findsNothing,
      );

      await tester.tap(_sendButton);
      await tester.pump();
      await tester.pump();

      expect(backend.bookings, hasLength(2));
      final first = backend.bookings[0];
      final resent = backend.bookings[1];
      expect(resent['station_id'], 11);
      expect(resent['arrival_time'], first['arrival_time']);
      expect(resent['departure_time'], first['departure_time']);
    });
  });
}
