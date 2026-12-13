import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

void main() {
  setUpAll(() => AppFonts.enabled = false);

  testWidgets('Dự báo gắn nhãn Mô phỏng và nằm cuối menu quản trị', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(1440, 900);
    addTearDown(tester.view.reset);
    final api = ApiClient(
      client: MockClient((request) async {
        final body = switch (request.url.path) {
          '/api/v1/auth/login' => {'access_token': 'fixture-token'},
          '/api/v1/auth/me' => {'user_id': 1, 'role': 'ADMIN'},
          _ => {'data': []},
        };
        return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
      }),
    );
    await api.login(email: 'admin@example.test', password: 'fixture');
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/admin/forecast', api: api),
    );
    await tester.pumpAndSettle();

    expect(find.text('Mô phỏng'), findsOneWidget);
    expect(find.text('Thử nghiệm'), findsNothing);
    final menu = find.textContaining(
      RegExp(
        r'^(Cụm điều phối|Duyệt trạm|Biểu giá điện|Giám sát solver|'
        r'Mô phỏng & Benchmark|Dự báo nhu cầu( \(thử nghiệm\))?)$',
      ),
    );
    final labels = tester.widgetList<Text>(menu).map((text) => text.data);
    expect(labels.last, 'Dự báo nhu cầu (thử nghiệm)');
  });

  testWidgets(
    'chưa có lịch sử thật: hướng dẫn bật mô phỏng rồi gửi include_simulated',
    (tester) async {
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = const Size(1440, 1400);
      addTearDown(tester.view.reset);
      final posts = <Map<String, dynamic>>[];
      final api = ApiClient(
        client: MockClient((request) async {
          if (request.url.path == '/api/v1/admin/forecast') {
            final body = jsonDecode(request.body) as Map<String, dynamic>;
            posts.add(body);
            if (body['include_simulated'] != true) {
              return http.Response.bytes(
                utf8.encode(
                  jsonEncode({
                    'detail': {
                      'code': 'FORECAST_NO_HISTORY',
                      'message': 'no history',
                    },
                  }),
                ),
                409,
              );
            }
            return http.Response.bytes(
              utf8.encode(
                jsonEncode({
                  'cluster_id': 1,
                  'model': 'HOURLY_MEAN',
                  'data_label': 'SIMULATED',
                  'predictions': [
                    {
                      'hour_start': '2026-12-14T08:00:00+07:00',
                      'pred_arrivals': 3,
                    },
                  ],
                }),
              ),
              200,
            );
          }
          final body = switch (request.url.path) {
            '/api/v1/auth/login' => {'access_token': 'fixture-token'},
            '/api/v1/auth/me' => {'user_id': 1, 'role': 'ADMIN'},
            '/api/v1/admin/clusters' => {
              'data': [
                {'cluster_id': 1, 'name': 'Hải Châu – Trung tâm'},
              ],
            },
            _ => {'data': []},
          };
          return http.Response.bytes(utf8.encode(jsonEncode(body)), 200);
        }),
      );
      await api.login(email: 'admin@example.test', password: 'fixture');
      await tester.pumpWidget(
        EvShareGridApp(initialLocation: '/admin/forecast', api: api),
      );
      await tester.pumpAndSettle();

      await tester.tap(find.text('Chạy dự báo AI'));
      await tester.pumpAndSettle();

      expect(find.text('Chưa có lịch sử check-in để dự báo'), findsOneWidget);
      expect(find.textContaining('HTTP 409'), findsNothing);

      await tester.tap(find.text('Bật dữ liệu mô phỏng'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Chạy dự báo AI'));
      await tester.pumpAndSettle();

      expect(posts.map((body) => body['include_simulated']), [false, true]);
      expect(find.text('Nhãn: Dự báo · dữ liệu Mô phỏng'), findsOneWidget);
      expect(find.text('3 lượt'), findsOneWidget);
    },
  );
}
