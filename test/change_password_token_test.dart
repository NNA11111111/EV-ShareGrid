import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('đổi mật khẩu thay token cũ bằng token mới máy chủ cấp', () async {
    SharedPreferences.setMockInitialValues({});
    final authHeaders = <String?>[];
    final api = ApiClient(
      baseUrl: 'https://api.example.test',
      client: MockClient((request) async {
        authHeaders.add(request.headers['authorization']);
        final Object body = switch (request.url.path) {
          '/api/v1/auth/login' => {'access_token': 'token-truoc'},
          '/api/v1/auth/change-password' => {
            'message': 'Đổi mật khẩu thành công.',
            'access_token': 'token-sau',
          },
          _ => {'user_id': 3, 'role': 'USER'},
        };
        return http.Response.bytes(
          utf8.encode(jsonEncode(body)),
          200,
          headers: {'content-type': 'application/json'},
        );
      }),
    );

    await api.login(email: 'user@example.test', password: 'mat-khau-cu');
    await api.changePassword(
      currentPassword: 'mat-khau-cu',
      newPassword: 'mat-khau-moi',
    );
    await api.getMe();

    expect(api.accessToken, 'token-sau');
    expect(authHeaders.last, 'Bearer token-sau');
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getString('access_token'), 'token-sau');
  });
}
