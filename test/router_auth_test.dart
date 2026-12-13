import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/main.dart';
import 'package:ev_sharegrid/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  setUpAll(() => AppFonts.enabled = false);
  testWidgets('guests can open onboarding deep links', (tester) async {
    await tester.pumpWidget(EvShareGridApp(initialLocation: '/onboarding/2'));
    await tester.pumpAndSettle();
    final router = GoRouter.of(tester.element(find.byType(Scaffold).first));
    String path() => router.routerDelegate.currentConfiguration.uri.path;
    expect(path(), '/onboarding/2');
    for (final target in ['/', '/onboarding/3', '/login', '/home']) {
      router.go(target);
      await tester.pumpAndSettle();
      expect(path(), target == '/home' ? '/login' : target);
    }
  });

  for (final (role, wrong, home) in [
    ('USER', '/admin', '/home'),
    ('HOST', '/admin/review', '/host/stations'),
    ('ADMIN', '/host/ports', '/admin/clusters'),
  ]) {
    testWidgets('$role về đúng trang và đăng xuất khi hết phiên', (
      tester,
    ) async {
      tester.view.devicePixelRatio = 1;
      tester.view.physicalSize = const Size(1200, 900);
      addTearDown(tester.view.reset);
      final expiry = DateTime.now().millisecondsSinceEpoch ~/ 1000 + 3600;
      final payload = base64Url.encode(
        utf8.encode(jsonEncode({'exp': expiry})),
      );
      final jwt = 'header.$payload.signature';
      final prefs = await SharedPreferences.getInstance();
      final api = ApiClient(
        client: MockClient((request) async {
          if (request.url.path == '/expired') return http.Response('{}', 401);
          final response = switch (request.url.path) {
            '/api/v1/auth/login' => {'access_token': jwt},
            '/api/v1/auth/me' => {
              'user_id': 4,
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
            _ => {'data': []},
          };
          return http.Response(jsonEncode(response), 200);
        }),
      );
      await tester.pumpWidget(EvShareGridApp(initialLocation: wrong, api: api));
      await tester.pumpAndSettle();
      final router = GoRouter.of(tester.element(find.byType(Scaffold).first));
      String path() => router.routerDelegate.currentConfiguration.uri.path;
      expect(path(), '/login');
      await api.login(email: 'example@example.test', password: 'test-only');
      await tester.pumpAndSettle();
      expect(path(), home);
      for (final target in [wrong, '/login']) {
        router.go(target);
        await tester.pumpAndSettle();
        expect(path(), home);
      }
      await expectLater(api.getJson('/expired'), throwsA(isA<ApiException>()));
      await tester.pumpAndSettle();
      expect(path(), '/login');
      expect(api.currentUser, isNull);
      expect(api.accessToken, isNull);
      expect(prefs.containsKey('access_token'), isFalse);
      expect(find.text('Phiên đăng nhập đã hết hạn'), findsOneWidget);
      if (role != 'USER') {
        await api.login(email: 'example@example.test', password: 'test-only');
        await tester.pumpAndSettle();
        await tester.tap(find.text('Đăng xuất'));
        await tester.pumpAndSettle();
        expect(path(), '/login');
        expect(api.accessToken, isNull);
        expect(prefs.containsKey('access_token'), isFalse);
        expect(find.text('Phiên đăng nhập đã hết hạn'), findsNothing);
      }
    });
  }

  testWidgets('reload giữ phiên hợp lệ và sau đăng xuất về login', (
    tester,
  ) async {
    final expiry = DateTime.now().millisecondsSinceEpoch ~/ 1000 + 3600;
    final payload = base64Url.encode(utf8.encode(jsonEncode({'exp': expiry})));
    final jwt = 'header.$payload.signature';
    final client = MockClient((request) async {
      if (request.url.path == '/api/v1/auth/login') {
        return http.Response(jsonEncode({'access_token': jwt}), 200);
      }
      if (request.url.path == '/api/v1/auth/me') {
        expect(request.headers['Authorization'], 'Bearer $jwt');
        return http.Response('{"user_id":4,"role":"USER","vehicles":[]}', 200);
      }
      return http.Response('{"data":[]}', 200);
    });
    final original = ApiClient(client: client);
    await original.login(email: 'example@example.test', password: 'test-only');

    final reloaded = ApiClient(client: client);
    await reloaded.restoreSession();
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/garage', api: reloaded),
    );
    await tester.pumpAndSettle();
    expect(find.text('Xe của tôi'), findsOneWidget);

    await reloaded.logout();
    final afterLogout = ApiClient(client: client);
    await afterLogout.restoreSession();
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pumpWidget(
      EvShareGridApp(initialLocation: '/garage', api: afterLogout),
    );
    await tester.pumpAndSettle();
    expect(find.text('Đăng nhập'), findsOneWidget);
    expect(afterLogout.accessToken, isNull);
  });

  testWidgets('USER chưa có xe được đưa tới Garage, thêm xe rồi mới vào app', (
    tester,
  ) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(430, 1000);
    addTearDown(tester.view.reset);
    var vehicles = <Map<String, dynamic>>[];
    final api = ApiClient(
      client: MockClient((request) async {
        final response = switch (request.url.path) {
          '/api/v1/auth/login' => {'access_token': 'fixture-token'},
          '/api/v1/auth/me' => {
            'user_id': 4,
            'role': 'USER',
            'vehicles': vehicles,
          },
          '/api/v1/vehicles' => {'data': vehicles},
          _ => {'data': []},
        };
        return http.Response(jsonEncode(response), 200);
      }),
    );
    await api.login(email: 'new@example.test', password: 'test-only');
    await tester.pumpWidget(EvShareGridApp(initialLocation: '/map', api: api));
    await tester.pumpAndSettle();
    final router = GoRouter.of(tester.element(find.byType(Scaffold).first));
    String path() => router.routerDelegate.currentConfiguration.uri.path;

    expect(path(), '/garage');
    expect(find.text('Tài khoản chưa có xe đăng ký.'), findsOneWidget);
    for (final target in ['/booking', '/home', '/sessions']) {
      router.go(target);
      await tester.pumpAndSettle();
      expect(path(), '/garage');
    }
    router.go('/profile');
    await tester.pumpAndSettle();
    expect(path(), '/profile');

    vehicles = [
      {'vehicle_id': 9, 'model_id': 1, 'plate_number': '43A-999.99'},
    ];
    await api.refreshMe();
    router.go('/map');
    await tester.pumpAndSettle();
    expect(path(), '/map');
  });
}
