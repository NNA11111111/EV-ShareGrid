import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/data/models.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/screens/user/booking_screen.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:ev_sharegrid/widgets/charts.dart';
import 'package:ev_sharegrid/widgets/common.dart';
import 'package:ev_sharegrid/widgets/glass.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// Lịch mẫu dạng `GET /api/v1/requests/{id}/schedule` (ticket 06 + 23).
Map<String, dynamic> _schedule({
  String solverStatus = 'OPTIMAL',
  String algorithm = 'MILP_MPC',
  int version = 1,
  String firstSlot = '2026-12-11T00:00:00+07:00',
  Map<String, dynamic> extra = const {},
}) {
  final start = DateTime.parse(firstSlot);
  return {
    'request_id': 41,
    'status': 'SCHEDULED',
    'solver_status': solverStatus,
    'algorithm': algorithm,
    'solve_ms': 17,
    'station_id': 24,
    'vehicle_id': 10,
    'arrival_time': '2026-12-10T19:00:00+07:00',
    'departure_time': '2026-12-11T07:00:00+07:00',
    'soc_now': 20.0,
    'soc_target': 80.0,
    'energy_needed_kwh': 7.0,
    'shortfall_kwh': 0.0,
    'expected_soc': 80.0,
    'estimated_cost_vnd': 11340.0,
    'reference_cost_vnd': 29484.0,
    'savings_vnd': 18144.0,
    'slots': [
      for (var i = 0; i < 4; i++)
        {
          'slot_start': start
              .add(Duration(minutes: 15 * i))
              .toUtc()
              .toIso8601String(),
          'port_id': 77,
          'port_code': 'P2',
          'power_kw': 7.0,
          'energy_kwh': 1.75,
          'tariff_tier': 'OFF_PEAK',
          'unit_price_vnd': 1620.0,
          'slot_cost_vnd': 2835.0,
          'version': version,
        },
    ],
    ...extra,
  };
}

class _Backend {
  _Backend(this.schedule);

  final Map<String, dynamic> schedule;
  final paths = <String>[];

  late final api = ApiClient(
    client: MockClient((request) async {
      final path = request.url.path;
      paths.add('${request.method} $path');
      final body = switch (path) {
        '/api/v1/auth/login' => {'access_token': 'fixture-token'},
        '/api/v1/auth/me' => {
          'user_id': 3,
          'role': 'USER',
          'vehicles': [
            {
              'vehicle_id': 9,
              'is_default': true,
              'nickname': 'Xe phụ',
              'plate_number': '43A-111.11',
              'connector_type': 'Type2',
              'battery_kwh': 18.0,
              'max_kw': 7.0,
              'default_soc_target': 90,
            },
            {
              'vehicle_id': 10,
              'nickname': 'Xe chính',
              'plate_number': '43A-222.22',
              'connector_type': 'Type2',
              'battery_kwh': 37.23,
              'max_kw': 11.0,
              'default_soc_target': 90,
            },
          ],
        },
        '/api/v1/requests/me' => {
          'data': [
            {'request_id': 41, 'status': 'SCHEDULED', 'station_id': 24},
          ],
        },
        '/api/v1/requests/41/schedule' => schedule,
        '/api/v1/requests/41/confirm' => {
          'request_id': 41,
          'status': 'CONFIRMED',
          'committed_kwh': 8.75,
          'commit_until': '2026-12-11T06:45:00+07:00',
        },
        '/api/v1/requests/41/cancel' => {
          'request_id': 41,
          'status': 'CANCELLED',
        },
        '/api/v1/stations' => {
          'data': [
            {'station_id': 23, 'name': 'Trạm 23', 'status': 'ACTIVE'},
            {'station_id': 24, 'name': 'Trạm 24', 'status': 'ACTIVE'},
          ],
        },
        '/api/v1/stations/24' => {
          'data': {'station_id': 24, 'name': 'Trạm 24', 'is_24h': true},
        },
        _ => {'data': []},
      };
      return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
    }),
  );
}

Future<_Backend> _open(
  WidgetTester tester,
  Map<String, dynamic> schedule, {
  String location = '/schedule?requestId=41',
}) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = const Size(430, 2400);
  addTearDown(tester.view.reset);
  final backend = _Backend(schedule);
  await backend.api.login(email: 'user@example.test', password: 'fixture');
  await tester.pumpWidget(
    EvShareGridApp(initialLocation: location, api: backend.api),
  );
  await tester.pumpAndSettle();
  return backend;
}

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('trục Gantt theo giờ Việt Nam: slot 01:00Z nằm ở 08h', (
    tester,
  ) async {
    await _open(tester, _schedule(firstSlot: '2026-12-11T01:00:00Z'));

    final chart = tester.widget<SlotScheduleChart>(
      find.byType(SlotScheduleChart),
    );
    expect(chart.slots.first.start, 8.0);
    expect(chart.from, 8.0);
  });

  testWidgets('dải giá của Gantt lấy từ tariff_tier của slot, không từ mock', (
    tester,
  ) async {
    final schedule = _schedule(firstSlot: '2026-12-10T22:00:00+07:00');
    final slots = schedule['slots'] as List;
    slots[2]['tariff_tier'] = 'OFF_PEAK';
    slots[0]['tariff_tier'] = 'NORMAL';
    slots[1]['tariff_tier'] = 'NORMAL';
    slots[3]['tariff_tier'] = 'OFF_PEAK';
    await _open(tester, schedule);

    final chart = tester.widget<SlotScheduleChart>(
      find.byType(SlotScheduleChart),
    );
    expect(
      [for (final b in chart.tariffBands) (b.start, b.end, b.band)],
      [(22.0, 22.5, TariffBand.normal), (22.5, 23.0, TariffBand.offPeak)],
    );
  });

  testWidgets('slot thiếu giá từ máy chủ không bị đoán đơn giá', (
    tester,
  ) async {
    final schedule = _schedule(firstSlot: '2026-12-10T19:00:00+07:00');
    for (final slot in schedule['slots'] as List) {
      (slot as Map)
        ..remove('tariff_tier')
        ..remove('unit_price_vnd')
        ..remove('slot_cost_vnd');
    }
    await _open(tester, schedule);

    expect(find.textContaining('4.212'), findsNothing);
    expect(find.textContaining('Cao điểm'), findsNothing);
    expect(find.text('Đơn giá: —'), findsNWidgets(4));
  });

  testWidgets('lịch FALLBACK hiện pill FALLBACK, version và mã cổng', (
    tester,
  ) async {
    await _open(
      tester,
      _schedule(solverStatus: 'FALLBACK', algorithm: 'LLF', version: 3),
    );

    expect(find.widgetWithText(Pill, 'FALLBACK'), findsOneWidget);
    expect(find.textContaining('v3'), findsWidgets);
    expect(find.textContaining('Cổng P2'), findsWidgets);
    expect(find.textContaining('Cổng 77'), findsNothing);
    expect(find.textContaining('Lịch dự phòng'), findsOneWidget);
  });

  testWidgets('tab Thông minh vẫn hiện thanh tab cùng thanh hành động', (
    tester,
  ) async {
    await _open(tester, _schedule(), location: '/schedule');

    expect(find.text('Xác nhận lịch'), findsOneWidget);
    expect(find.byType(GlassActionBar), findsOneWidget);
    final nav = tester.widget<GlassNavBar>(find.byType(GlassNavBar));
    expect(nav.current, UserTab.smart);
  });

  testWidgets('màn kết quả lịch không có nút back', (tester) async {
    await _open(tester, _schedule(), location: '/schedule');

    expect(find.text('Kết quả lịch sạc'), findsOneWidget);
    expect(find.byIcon(Icons.arrow_back_rounded), findsNothing);
  });

  testWidgets('Hủy & đặt lại: hủy yêu cầu rồi mở form điền sẵn', (
    tester,
  ) async {
    final backend = await _open(
      tester,
      _schedule(extra: {'soc_now': 25.0, 'soc_target': 85.0}),
    );
    expect(find.text('Sửa'), findsNothing);

    await tester.tap(find.text('Hủy & đặt lại'));
    await tester.pumpAndSettle();
    await tester.tap(
      find.descendant(
        of: find.byType(AlertDialog),
        matching: find.text('Hủy & đặt lại'),
      ),
    );
    await tester.pumpAndSettle();

    expect(backend.paths, contains('POST /api/v1/requests/41/cancel'));
    final booking = tester.widget<BookingScreen>(find.byType(BookingScreen));
    expect(booking.stationId, 24);
    expect(find.textContaining('Xe chính · 43A-222.22'), findsOneWidget);
    expect(find.textContaining('(85 − 25)%'), findsOneWidget);
  });

  group('thẻ tóm tắt', () {
    testWidgets('có tiết kiệm: pin + giờ rời, tổng tiền, mốc tham chiếu', (
      tester,
    ) async {
      await _open(tester, _schedule());

      final card = find.byKey(const ValueKey('schedule-summary'));
      expect(card, findsOneWidget);
      String text() => tester
          .widgetList<Text>(
            find.descendant(of: card, matching: find.byType(Text)),
          )
          .map((t) => t.data ?? t.textSpan?.toPlainText() ?? '')
          .join(' | ');
      expect(text(), contains('80%'));
      expect(text(), contains('07:00'));
      expect(text(), contains('11.340 đ'));
      expect(text(), contains('18.144 đ'));
      expect(text(), contains('so với sạc ngay khi cắm (mốc tham chiếu)'));
    });

    testWidgets('tiết kiệm ≤ 0: câu trung thực thay vì số 0', (tester) async {
      await _open(
        tester,
        _schedule(extra: {'reference_cost_vnd': 11340.0, 'savings_vnd': 0.0}),
      );

      final card = find.byKey(const ValueKey('schedule-summary'));
      expect(
        find.descendant(
          of: card,
          matching: find.textContaining('không rẻ hơn sạc ngay khi cắm'),
        ),
        findsOneWidget,
      );
      expect(
        find.descendant(of: card, matching: find.textContaining('Tiết kiệm')),
        findsNothing,
      );
    });

    testWidgets('tiết kiệm âm: không hiện số âm, giữ câu trung thực', (
      tester,
    ) async {
      await _open(
        tester,
        _schedule(
          extra: {'reference_cost_vnd': 9000.0, 'savings_vnd': -2340.0},
        ),
      );

      final card = find.byKey(const ValueKey('schedule-summary'));
      expect(
        find.descendant(
          of: card,
          matching: find.textContaining('không rẻ hơn sạc ngay khi cắm'),
        ),
        findsOneWidget,
      );
      expect(find.textContaining('-2.340'), findsNothing);
      expect(find.textContaining('−2.340'), findsNothing);
      expect(find.textContaining('Tiết kiệm -'), findsNothing);
    });

    testWidgets('thiếu trường mới: không lỗi, ẩn dòng tiết kiệm', (
      tester,
    ) async {
      final legacy = _schedule()
        ..remove('reference_cost_vnd')
        ..remove('savings_vnd')
        ..remove('departure_time');
      await _open(tester, legacy);

      expect(tester.takeException(), isNull);
      final card = find.byKey(const ValueKey('schedule-summary'));
      expect(card, findsOneWidget);
      expect(
        find.descendant(of: card, matching: find.textContaining('11.340 đ')),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: card,
          matching: find.textContaining('mốc tham chiếu'),
        ),
        findsNothing,
      );
      expect(
        find.descendant(
          of: card,
          matching: find.textContaining('không rẻ hơn'),
        ),
        findsNothing,
      );
    });

    testWidgets('hiện lượng điện cam kết khi máy chủ trả committed_kwh', (
      tester,
    ) async {
      await _open(tester, _schedule(extra: {'committed_kwh': 6.5}));

      final card = find.byKey(const ValueKey('schedule-summary'));
      expect(
        find.descendant(of: card, matching: find.textContaining('6,5 kWh')),
        findsOneWidget,
      );
    });

    testWidgets('bấm Xác nhận lịch hiện ngay cam kết năng lượng và hạn', (
      tester,
    ) async {
      await _open(tester, _schedule());
      final card = find.byKey(const ValueKey('schedule-summary'));
      expect(
        find.descendant(of: card, matching: find.textContaining('Cam kết')),
        findsNothing,
      );

      await tester.tap(find.text('Xác nhận lịch'));
      await tester.pumpAndSettle();

      expect(
        find.descendant(
          of: card,
          matching: find.text('Cam kết cấp 8,75 kWh trước 06:45'),
        ),
        findsOneWidget,
      );
    });
  });

  group('theo trạng thái request', () {
    Map<String, dynamic> released(String status) => _schedule(
      extra: {
        'status': status,
        'schedule_active': false,
        'figures_source': null,
        'slots': <Map<String, dynamic>>[],
        'expected_soc': null,
        'fulfillment_pct': null,
        'estimated_cost_vnd': null,
        'reference_cost_vnd': null,
        'savings_vnd': null,
        'shortfall_kwh': null,
        'explanation': null,
      },
    )..remove('solver_status');

    for (final (status, text) in const [
      ('CANCELLED', 'đã hủy'),
      ('NO_SHOW', 'không check-in'),
      ('FAILED', 'không được xếp lịch'),
    ]) {
      testWidgets('$status: báo không còn lịch, ẩn số dự kiến', (tester) async {
        await _open(tester, released(status));

        final notice = find.byKey(const ValueKey('schedule-status-notice'));
        expect(notice, findsOneWidget);
        expect(
          find.descendant(of: notice, matching: find.textContaining(text)),
          findsOneWidget,
        );
        expect(find.byKey(const ValueKey('schedule-summary')), findsNothing);
        expect(find.text('Đáp ứng nhu cầu'), findsNothing);
        expect(find.textContaining('Pin dự kiến'), findsNothing);
        expect(find.textContaining('Tiết kiệm'), findsNothing);
        expect(find.text('Lịch theo slot 15 phút'), findsNothing);
        expect(find.textContaining('API chưa'), findsNothing);
        expect(find.text('Không còn lịch hiệu lực.'), findsOneWidget);
      });
    }

    testWidgets('DONE: số liệu từ phiên sạc thật, không dùng pin dự kiến', (
      tester,
    ) async {
      await _open(
        tester,
        _schedule(
          extra: {
            'status': 'DONE',
            'schedule_active': false,
            'figures_source': 'SESSION',
            'expected_soc': null,
            'estimated_cost_vnd': null,
            'actual_cost_vnd': 5670.0,
            'soc_end': 32.4,
            'fulfillment_pct': 4.8,
            'shortfall_kwh': 19.7,
            'reference_cost_vnd': 5670.0,
            'savings_vnd': 0.0,
            'explanation': 'Đủ nhu cầu trước giờ rời.',
          },
        ),
      );

      expect(
        find.byKey(const ValueKey('schedule-status-notice')),
        findsOneWidget,
      );
      final card = find.byKey(const ValueKey('schedule-summary'));
      expect(
        find.descendant(of: card, matching: find.text('Pin lúc rút 32,4%')),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: card,
          matching: find.text('Tiền điện thực tế 5.670 đ'),
        ),
        findsOneWidget,
      );
      expect(find.textContaining('Pin dự kiến'), findsNothing);
      expect(find.text('4.8%'), findsOneWidget);
      expect(find.text('Slot đã sạc'), findsOneWidget);
      expect(find.textContaining('Đủ nhu cầu'), findsNothing);
    });

    testWidgets('PENDING chưa có slot: câu dễ hiểu thay câu kỹ thuật', (
      tester,
    ) async {
      await _open(
        tester,
        _schedule(
          extra: {
            'status': 'PENDING',
            'slots': <Map<String, dynamic>>[],
            'schedule_active': true,
            'figures_source': 'SCHEDULE',
          },
        ),
      );

      expect(find.textContaining('API chưa'), findsNothing);
      expect(find.text('Yêu cầu đang chờ bộ xếp lịch.'), findsOneWidget);
    });
  });
}
