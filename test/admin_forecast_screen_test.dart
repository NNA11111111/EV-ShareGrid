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
}
