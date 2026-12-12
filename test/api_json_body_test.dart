import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

typedef _Call = Future<Object?> Function(ApiClient api);

/// V2-21: mọi hàm gửi body JSON phải đặt `Content-Type: application/json`.
/// Thiếu header đó gói `http` gán `text/plain; charset=utf-8` và FastAPI trả
/// 422 ("Input should be a valid dictionary…"). Widget test dùng API giả nên
/// không thấy lỗi này; ở đây bắt request thật bằng [MockClient].
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late List<http.Request> requests;
  late ApiClient api;

  ApiClient newClient() => ApiClient(
    baseUrl: 'https://api.example.test',
    client: MockClient((request) async {
      requests.add(request);
      final Object body = switch (request.url.path) {
        '/api/v1/auth/login' ||
        '/api/v1/auth/register' => {'access_token': 'signed-token'},
        '/api/v1/auth/me' => {'user_id': 3, 'role': 'USER'},
        _ => {'ok': true},
      };
      return http.Response.bytes(
        utf8.encode(jsonEncode(body)),
        200,
        headers: {'content-type': 'application/json'},
      );
    }),
  );

  void expectJsonBody(
    http.Request request, {
    required String method,
    required String path,
  }) {
    expect(request.method, method);
    expect(request.url.path, path);
    expect(
      request.headers['content-type'],
      startsWith('application/json'),
      reason: '$method $path phải gửi Content-Type: application/json',
    );
    expect(jsonDecode(request.body), isA<Map<String, dynamic>>());
  }

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    requests = [];
    api = newClient();
    await api.login(email: 'user@example.test', password: 'secret');
    requests.clear();
  });

  test('login và register gửi JSON, không kèm Authorization', () async {
    final fresh = newClient();
    requests.clear();
    await fresh.register(
      fullName: 'Người dùng',
      email: 'new@example.test',
      password: 'secret123',
    );
    await fresh.login(email: 'new@example.test', password: 'secret123');

    final writes = requests.where((r) => r.method == 'POST').toList();
    expect(writes, hasLength(2));
    expectJsonBody(writes[0], method: 'POST', path: '/api/v1/auth/register');
    expectJsonBody(writes[1], method: 'POST', path: '/api/v1/auth/login');
    for (final request in writes) {
      expect(request.headers['authorization'], isNull);
    }
  });

  final writes = <String, (String, String, _Call)>{
    // Bốn hàm lỗi V2-21: trước đây dùng `_client.post/patch` với `_headers`.
    'createVehicle': (
      'POST',
      '/api/v1/vehicles',
      (api) => api.createVehicle(modelId: 1, licensePlate: '43A-123.45'),
    ),
    'updateVehicle': (
      'PATCH',
      '/api/v1/vehicles/7',
      (api) => api.updateVehicle(7, nickname: 'Xe đi làm', isDefault: true),
    ),
    'updateProfile': (
      'PATCH',
      '/api/v1/auth/me',
      (api) => api.updateProfile(fullName: 'Nguyễn Văn A', phone: '0905'),
    ),
    'changePassword': (
      'POST',
      '/api/v1/auth/change-password',
      (api) => api.changePassword(
        currentPassword: 'secret',
        newPassword: 'secret-moi',
      ),
    ),
    // Các hàm ghi khác: giữ cho mọi body JSON đi chung một đường.
    'submitBooking': (
      'POST',
      '/api/v1/requests',
      (api) => api.submitBooking(
        userId: 3,
        vehicleId: 101,
        stationId: 11,
        arrivalTime: '2026-11-20T08:00:00+07:00',
        departureTime: '2026-11-20T17:30:00+07:00',
        socNow: 30,
        socTarget: 80,
        idempotencyKey: 'booking-1',
      ),
    ),
    'submitWalkIn': (
      'POST',
      '/api/v1/requests/walk-in',
      (api) => api.submitWalkIn(
        userId: 3,
        vehicleId: 101,
        stationId: 11,
        departureTime: '2026-11-20T17:30:00+07:00',
        socNow: 30,
        socTarget: 80,
        idempotencyKey: 'walkin-1',
      ),
    ),
    'confirmRequest': (
      'POST',
      '/api/v1/requests/5/confirm',
      (api) => api.confirmRequest(5),
    ),
    'cancelRequest': (
      'POST',
      '/api/v1/requests/5/cancel',
      (api) => api.cancelRequest(5),
    ),
    'checkinRequest': (
      'POST',
      '/api/v1/requests/5/checkin',
      (api) => api.checkinRequest(5),
    ),
    'stopRequest': (
      'POST',
      '/api/v1/requests/5/stop',
      (api) => api.stopRequest(5),
    ),
    'completeRequest': (
      'POST',
      '/api/v1/requests/5/complete',
      (api) => api.completeRequest(5),
    ),
    'reportLate': (
      'POST',
      '/api/v1/requests/5/late',
      (api) => api.reportLate(5, delayMinutes: 15),
    ),
    'createHostStation': (
      'POST',
      '/api/v1/host/stations',
      (api) => api.createHostStation({'name': 'Trạm mới'}),
    ),
    'updateHostStation': (
      'PATCH',
      '/api/v1/host/stations/10',
      (api) => api.updateHostStation(10, {'service_fee_vnd': 5000}),
    ),
    'changeHostStationStatus': (
      'PATCH',
      '/api/v1/host/stations/10/status',
      (api) => api.changeHostStationStatus(10, 'MAINTENANCE'),
    ),
    'addHostPort': (
      'POST',
      '/api/v1/host/stations/10/ports',
      (api) => api.addHostPort(10, {'port_code': 'P5'}),
    ),
    'changeHostPortStatus': (
      'PATCH',
      '/api/v1/host/ports/3/status',
      (api) => api.changeHostPortStatus(3, 'OFFLINE'),
    ),
    'createCluster': (
      'POST',
      '/api/v1/admin/clusters',
      (api) => api.createCluster({'name': 'Cụm mới', 'grid_limit_kw': 300}),
    ),
    'rejectStation': (
      'PATCH',
      '/api/v1/admin/stations/10/reject',
      (api) => api.rejectStation(10, 'Thiếu ảnh'),
    ),
    'lockStation': (
      'PATCH',
      '/api/v1/admin/stations/10/lock',
      (api) => api.lockStation(10, 'Vi phạm'),
    ),
    'updateClusterLimit': (
      'PATCH',
      '/api/v1/admin/clusters/1',
      (api) => api.updateClusterLimit(1, 480),
    ),
    'replaceClusterTariffs': (
      'PUT',
      '/api/v1/admin/clusters/1/tariffs',
      (api) => api.replaceClusterTariffs(1, const [], validFrom: '2026-12-13'),
    ),
    'verifyStation': (
      'PATCH',
      '/api/v1/admin/stations/10/verify',
      (api) => api.verifyStation(10, true),
    ),
    'runBenchmark': (
      'POST',
      '/api/v1/admin/benchmark/run',
      (api) => api.runBenchmark(scenarioId: 1, algorithms: const ['LLF']),
    ),
    'runForecast': (
      'POST',
      '/api/v1/admin/forecast',
      (api) => api.runForecast(1, 'HOURLY_MEAN'),
    ),
    'trainForecast': (
      'POST',
      '/api/v1/admin/forecast/train',
      (api) => api.trainForecast(1),
    ),
  };

  for (final MapEntry(key: name, value: (method, path, call))
      in writes.entries) {
    test('$name gửi body JSON với Content-Type application/json', () async {
      await call(api);

      expect(requests, hasLength(1));
      final request = requests.single;
      expectJsonBody(request, method: method, path: path);
      expect(request.headers['authorization'], 'Bearer signed-token');
    });
  }

  test('createVehicle gửi đúng các trường xe', () async {
    await api.createVehicle(
      modelId: 4,
      licensePlate: '43A-123.45',
      nickname: 'Xe nhà',
      defaultSocTarget: 90,
      isDefault: true,
    );

    expect(jsonDecode(requests.single.body), {
      'model_id': 4,
      'license_plate': '43A-123.45',
      'nickname': 'Xe nhà',
      'default_soc_target': 90.0,
      'is_default': true,
    });
  });

  test('updateProfile cập nhật currentUser từ phản hồi', () async {
    final user = await api.updateProfile(fullName: 'Nguyễn Văn A');

    expect(jsonDecode(requests.single.body), {'full_name': 'Nguyễn Văn A'});
    expect(user['user_id'], 3);
    expect(api.currentUser, user);
  });
}
