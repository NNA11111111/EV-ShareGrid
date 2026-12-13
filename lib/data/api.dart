import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';

import 'charging_time.dart';

final String apiBase = const bool.hasEnvironment('API_BASE_URL')
    ? const String.fromEnvironment('API_BASE_URL')
    : kIsWeb
    ? (kReleaseMode ? '' : 'http://localhost:8000')
    : defaultTargetPlatform == TargetPlatform.android
    ? 'http://10.0.2.2:8000'
    : 'http://localhost:8000';

class ApiException implements Exception {
  const ApiException(
    this.statusCode,
    this.message, {
    this.code,
    this.suggestions = const [],
  });

  final int statusCode;

  /// `detail.message` (tiếng Việt) of the shared error contract, or the plain
  /// `detail` string of older routes.
  final String message;

  /// `detail.code` (UPPER_SNAKE) when the route uses the shared contract.
  final String? code;

  /// `detail.suggestions`; each item is a map with a `type`.
  final List<Map<String, dynamic>> suggestions;

  String get userMessage => switch (statusCode) {
    401 => 'Vui lòng đăng nhập lại. (HTTP 401)',
    403 => 'Tài khoản không có quyền thực hiện thao tác này. (HTTP 403)',
    _ => '$message (HTTP $statusCode)',
  };

  @override
  String toString() => 'HTTP $statusCode: $message';
}

/// The credentials were accepted, but the account could not be loaded.
class ProfileLoadException implements Exception {
  const ProfileLoadException(this.cause);

  final Exception cause;
}

class ApiClient extends ChangeNotifier {
  ApiClient({http.Client? client, String? baseUrl})
    : _client = client ?? http.Client(),
      _baseUrl = (baseUrl ?? apiBase).replaceFirst(RegExp(r'/+$'), '');

  static const _tokenKey = 'access_token';
  final http.Client _client;
  final String _baseUrl;
  String? _accessToken;
  Map<String, dynamic>? currentUser;
  Map<String, dynamic>? _lastBooking;
  int _sessionVersion = 0;
  bool _expired = false;

  bool get sessionExpired => _expired;

  String? get accessToken => _accessToken;
  String? get role => currentUser?['role']?.toString().toUpperCase();

  bool get needsFirstVehicle =>
      role == 'USER' &&
      currentUser?['vehicles'] is List &&
      (currentUser!['vehicles'] as List).isEmpty;
  int? get lastRequestId => (_lastBooking?['request_id'] as num?)?.toInt();
  Map<String, dynamic>? get lastBooking => _lastBooking;

  Map<String, String> get _headers => {
    'Accept': 'application/json',
    if (_accessToken case final token?) 'Authorization': 'Bearer $token',
  };

  Future<Map<String, dynamic>> login({
    required String email,
    required String password,
  }) => _authenticate('/api/v1/auth/login', {
    'email': email,
    'password': password,
  });

  Future<Map<String, dynamic>> register({
    required String fullName,
    required String email,
    required String password,
  }) => _authenticate('/api/v1/auth/register', {
    'full_name': fullName,
    'email': email,
    'password': password,
  });

  Future<Map<String, dynamic>> _authenticate(
    String path,
    Map<String, dynamic> body,
  ) async {
    final cleared = logout();
    final version = _sessionVersion;
    await cleared;
    const timeout = Duration(seconds: 15);
    final result = await postJson(
      path,
      body: body,
      includeAuthorization: false,
    ).timeout(timeout);
    if (version != _sessionVersion) throw StateError('Phiên đã thay đổi.');
    final token = result['access_token'];
    if (token is! String || token.isEmpty) {
      throw const FormatException('API không trả access_token hợp lệ.');
    }
    _accessToken = token;
    try {
      final Map<String, dynamic> user;
      try {
        user = await getMe().timeout(timeout);
      } on Exception catch (error) {
        throw ProfileLoadException(error);
      }
      if (version != _sessionVersion) throw StateError('Phiên đã thay đổi.');
      final prefs = await SharedPreferences.getInstance();
      if (version != _sessionVersion) throw StateError('Phiên đã thay đổi.');
      if (!await prefs.setString(_tokenKey, token)) {
        throw StateError('Không thể lưu phiên đăng nhập.');
      }
      if (version != _sessionVersion) throw StateError('Phiên đã thay đổi.');
      currentUser = user;
      notifyListeners();
      return user;
    } catch (_) {
      if (version == _sessionVersion) await logout();
      rethrow;
    }
  }

  Future<void> restoreSession() async {
    final version = _sessionVersion;
    final prefs = await SharedPreferences.getInstance();
    if (version != _sessionVersion) return;
    final token = prefs.getString(_tokenKey);
    if (token == null) return;
    if (!_hasValidExpiry(token)) {
      await logout(expired: true);
      return;
    }

    _accessToken = token;
    try {
      final user = await getMe().timeout(const Duration(seconds: 10));
      if (version != _sessionVersion) return;
      currentUser = user;
      notifyListeners();
    } catch (_) {
      // A 401 already clears storage. Keep the saved JWT on a network failure
      // so a later startup can retry, but only grant access after /me succeeds.
      if (version == _sessionVersion) {
        _accessToken = null;
        currentUser = null;
        notifyListeners();
      }
    }
  }

  bool _hasValidExpiry(String token) {
    final parts = token.split('.');
    if (parts.length != 3) return false;
    try {
      final payload = jsonDecode(
        utf8.decode(base64Url.decode(base64Url.normalize(parts[1]))),
      );
      final expiry = payload is Map ? payload['exp'] : null;
      return expiry is num &&
          expiry > DateTime.now().millisecondsSinceEpoch / 1000;
    } on FormatException {
      return false;
    }
  }

  Future<void> logout({bool expired = false}) async {
    final version = ++_sessionVersion;
    _expired = expired;
    _accessToken = null;
    currentUser = null;
    _lastBooking = null;
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.remove(_tokenKey);
    } finally {
      if (version == _sessionVersion) notifyListeners();
    }
  }

  Future<Map<String, dynamic>> getMe() => getJson('/api/v1/auth/me');

  /// Reloads the signed-in profile (including its vehicles) into
  /// [currentUser], so every screen sees writes made elsewhere in the app.
  Future<Map<String, dynamic>> refreshMe() async {
    final version = _sessionVersion;
    final user = await getMe();
    if (version != _sessionVersion) throw StateError('Phiên đã thay đổi.');
    currentUser = user;
    notifyListeners();
    return user;
  }

  Future<Map<String, dynamic>> submitBooking({
    required int userId,
    required int vehicleId,
    required int stationId,
    required String arrivalTime,
    required String departureTime,
    required double socNow,
    required double socTarget,
    required String idempotencyKey,
    bool hourlyRounding = false,
  }) async {
    final token = _accessToken;
    final result = await postJson(
      '/api/v1/requests',
      body: {
        'user_id': userId,
        'vehicle_id': vehicleId,
        'station_id': stationId,
        'arrival_time': arrivalTime,
        'departure_time': departureTime,
        'soc_now': socNow,
        'soc_target': socTarget,
        'idempotency_key': idempotencyKey,
        'hourly_rounding': hourlyRounding,
      },
    );
    if (token != null && token == _accessToken) {
      _lastBooking = Map.unmodifiable(result);
    }
    return result;
  }

  /// Charging without booking (`POST /requests/walk-in`): the server sets the
  /// arrival to now and queues the request at the station. Same 202 +
  /// `job_id` path and errors as [submitBooking], plus `walk_in` (queue
  /// state, position, ETA estimate or held port).
  Future<Map<String, dynamic>> submitWalkIn({
    required int userId,
    required int vehicleId,
    required int stationId,
    required String departureTime,
    required double socNow,
    required double socTarget,
    required String idempotencyKey,
  }) async {
    final token = _accessToken;
    final result = await postJson(
      '/api/v1/requests/walk-in',
      body: {
        'user_id': userId,
        'vehicle_id': vehicleId,
        'station_id': stationId,
        'departure_time': departureTime,
        'soc_now': socNow,
        'soc_target': socTarget,
        'idempotency_key': idempotencyKey,
      },
    );
    if (token != null && token == _accessToken) {
      _lastBooking = Map.unmodifiable(result);
    }
    return result;
  }

  /// Current virtual-queue state of an own walk-in request.
  Future<Map<String, dynamic>> getWalkIn(int requestId) =>
      getJson('/api/v1/requests/$requestId/walk-in');

  /// Optimization job status (`GET /jobs/{id}`), following a superseded job
  /// to the current one.
  Future<Map<String, dynamic>> getJob(int jobId) =>
      getJson('/api/v1/jobs/$jobId');

  Future<Map<String, dynamic>> getRequestSchedule(int requestId) =>
      getJson('/api/v1/requests/$requestId/schedule');

  Future<Map<String, dynamic>> confirmRequest(int requestId) =>
      postJson('/api/v1/requests/$requestId/confirm', body: const {});

  Future<Map<String, dynamic>> cancelRequest(int requestId) =>
      postJson('/api/v1/requests/$requestId/cancel', body: const {});

  Future<Map<String, dynamic>> checkinRequest(int requestId) =>
      postJson('/api/v1/requests/$requestId/checkin', body: const {});

  /// "Rời sớm / Dừng sạc": CHARGING → DONE (`stop_reason` USER_STOPPED).
  Future<Map<String, dynamic>> stopRequest(int requestId) =>
      postJson('/api/v1/requests/$requestId/stop', body: const {});

  /// Normal end of a session: CHARGING → DONE (`stop_reason` COMPLETED).
  Future<Map<String, dynamic>> completeRequest(int requestId) =>
      postJson('/api/v1/requests/$requestId/complete', body: const {});

  /// Reports a later arrival before check-in; the cluster is re-optimized.
  Future<Map<String, dynamic>> reportLate(
    int requestId, {
    required int delayMinutes,
  }) => postJson(
    '/api/v1/requests/$requestId/late',
    body: {'delay_minutes': delayMinutes},
  );

  /// Session progress estimated from the committed schedule
  /// (`is_simulated: true`, no telemetry).
  Future<Map<String, dynamic>> getRequestProgress(int requestId) =>
      getJson('/api/v1/requests/$requestId/progress');

  /// Benchmark history, newest first; [scenarioId] limits it to one scenario.
  /// `source` says where the rows come from (`benchmark_result` table or the
  /// `benchmark_real.json` report used while the table is empty).
  Future<Map<String, dynamic>> getBenchmark({int? scenarioId}) => getJson(
    scenarioId == null
        ? '/api/v1/admin/benchmark'
        : '/api/v1/admin/benchmark?scenario_id=$scenarioId',
  ).timeout(const Duration(seconds: 10));

  /// Scenarios in `simulation_scenario` plus unregistered AI Engine ones,
  /// each with `runnable` (descriptive-only scenarios cannot be run).
  Future<Map<String, dynamic>> getBenchmarkScenarios() => getJson(
    '/api/v1/admin/benchmark/scenarios',
  ).timeout(const Duration(seconds: 10));

  /// Queue per cluster, totals and latest optimization jobs (ADMIN).
  Future<Map<String, dynamic>> getAdminJobs({int limit = 50}) =>
      _getMonitoring('/api/v1/admin/jobs?limit=$limit', 'jobs');

  /// Latest operational optimization runs and their summary (ADMIN).
  Future<Map<String, dynamic>> getAdminRuns({int limit = 50}) =>
      _getMonitoring('/api/v1/admin/runs?limit=$limit', 'runs');

  Future<Map<String, dynamic>> _getMonitoring(String path, String key) async {
    final result = await getJson(path).timeout(const Duration(seconds: 10));
    if (result[key] is! List) {
      throw FormatException('Máy chủ không trả danh sách $key hợp lệ.');
    }
    return result;
  }

  Future<List<Map<String, dynamic>>> getMyRequests({int limit = 50}) =>
      _getRows('/api/v1/requests/me?limit=$limit');

  Future<List<Map<String, dynamic>>> getHostStations() =>
      _getRows('/api/v1/host/stations');

  Future<Map<String, dynamic>> createHostStation(Map<String, dynamic> fields) =>
      postJson('/api/v1/host/stations', body: fields);

  /// Partial edit of an owned station (`PATCH /host/stations/{id}`); only
  /// the given fields change. A REJECTED station goes back to PENDING.
  Future<Map<String, dynamic>> updateHostStation(
    int stationId,
    Map<String, dynamic> fields,
  ) => _writeJson('PATCH', '/api/v1/host/stations/$stationId', fields);

  /// Puts a whole approved station into ACTIVE / MAINTENANCE / OFFLINE.
  /// [expectedBackAt] only applies when it is taken out of service.
  Future<Map<String, dynamic>> changeHostStationStatus(
    int stationId,
    String status, {
    DateTime? expectedBackAt,
  }) => _writeJson('PATCH', '/api/v1/host/stations/$stationId/status', {
    'status': status,
    if (expectedBackAt != null)
      'expected_back_at': formatVietnamIso(expectedBackAt),
  });

  /// Monthly report of an owned station; [month] is `YYYY-MM`.
  Future<Map<String, dynamic>> getHostMonthlyReport(
    int stationId,
    String month,
  ) => getJson(
    '/api/v1/host/reports/monthly?station_id=$stationId&month=$month',
  );

  /// Same report as CSV text (UTF-8 with BOM, CRLF) for Excel.
  Future<String> getHostMonthlyReportCsv(int stationId, String month) =>
      getText(
        '/api/v1/host/reports/monthly'
        '?station_id=$stationId&month=$month&format=csv',
      );

  Future<Map<String, dynamic>> addHostPort(
    int stationId,
    Map<String, dynamic> fields,
  ) => postJson('/api/v1/host/stations/$stationId/ports', body: fields);

  /// [expectedBackAt] only applies to MAINTENANCE/OFFLINE and is sent as
  /// Vietnam time (`+07:00`).
  Future<Map<String, dynamic>> changeHostPortStatus(
    int portId,
    String status, {
    DateTime? expectedBackAt,
  }) => _writeJson('PATCH', '/api/v1/host/ports/$portId/status', {
    'status': status,
    if (expectedBackAt != null)
      'expected_back_at': formatVietnamIso(expectedBackAt),
  });

  /// ACTIVE clusters a HOST may register a station in (`GET /clusters`).
  Future<List<Map<String, dynamic>>> getClusters() =>
      _getRows('/api/v1/clusters');

  Future<List<Map<String, dynamic>>> getHostSchedule(int stationId) =>
      _getRows('/api/v1/host/stations/$stationId/schedule', key: 'slots');

  Future<List<Map<String, dynamic>>> getAdminClusters() =>
      _getRows('/api/v1/admin/clusters');

  /// Stations of one status, or of every status (incl. REJECTED/LOCKED) when
  /// [status] is null.
  Future<List<Map<String, dynamic>>> getAdminStations(String? status) =>
      _getRows(
        status == null
            ? '/api/v1/admin/stations'
            : '/api/v1/admin/stations?status=$status',
      );

  /// Creates a cluster (`POST /admin/clusters`); it has no tariff yet.
  Future<Map<String, dynamic>> createCluster(Map<String, dynamic> fields) =>
      postJson('/api/v1/admin/clusters', body: fields);

  /// PENDING → REJECTED; the HOST is notified with [reason].
  Future<Map<String, dynamic>> rejectStation(int id, String reason) =>
      _writeJson('PATCH', '/api/v1/admin/stations/$id/reject', {
        'reason': reason,
      });

  /// Any status → LOCKED; booked requests there fail and their users are
  /// notified. Unlock with [verifyStation] `true`.
  Future<Map<String, dynamic>> lockStation(int id, String reason) => _writeJson(
    'PATCH',
    '/api/v1/admin/stations/$id/lock',
    {'reason': reason},
  );

  /// `GET /admin/audit-logs`, newest first; [filters] are the query
  /// parameters (`actor_role`, `action`, `entity_type`, `entity_id`, …).
  Future<Map<String, dynamic>> getAuditLogs({
    int limit = 50,
    int offset = 0,
    Map<String, String> filters = const {},
  }) => getJson(
    '/api/v1/admin/audit-logs?${Uri(queryParameters: {'limit': '$limit', 'offset': '$offset', ...filters}).query}',
  );

  Future<Map<String, dynamic>> updateClusterLimit(int id, double kw) =>
      _writeJson('PATCH', '/api/v1/admin/clusters/$id', {'grid_limit_kw': kw});

  /// Replaces a cluster's tariff set from [validFrom] (`YYYY-MM-DD`, Vietnam
  /// date); every day type must cover 00:00–24:00 without gaps or overlaps.
  Future<Map<String, dynamic>> replaceClusterTariffs(
    int clusterId,
    List<Map<String, dynamic>> tariffs, {
    required String validFrom,
  }) => _writeJson('PUT', '/api/v1/admin/clusters/$clusterId/tariffs', {
    'tariffs': tariffs,
    'valid_from': validFrom,
  });

  Future<Map<String, dynamic>> verifyStation(int id, bool verified) =>
      _writeJson('PATCH', '/api/v1/admin/stations/$id/verify', {
        'verified': verified,
      });

  /// Runs [algorithms] on a scenario and stores the measured results.
  /// [scenarioId] is a DB id (`int`) or an AI Engine key / snapshot label
  /// (`String`); a [snapshot] is only sent with a string label.
  Future<Map<String, dynamic>> runBenchmark({
    required Object scenarioId,
    required List<String> algorithms,
    int repeats = 1,
    Map<String, dynamic>? snapshot,
  }) => postJson(
    '/api/v1/admin/benchmark/run',
    body: {
      'scenario_id': scenarioId,
      'algorithms': algorithms,
      'repeats': repeats,
      'snapshot': ?snapshot,
    },
  ).timeout(const Duration(seconds: 125));

  Future<Map<String, dynamic>> runForecast(
    int clusterId,
    String model, {
    bool includeSimulated = false,
  }) => postJson(
    '/api/v1/admin/forecast',
    body: {
      'cluster_id': clusterId,
      'horizon_hours': 24,
      'model': model,
      'include_simulated': includeSimulated,
    },
  ).timeout(const Duration(seconds: 20));

  /// Huấn luyện lại Hourly Mean + Random Forest + XGBoost cho một cụm.
  Future<Map<String, dynamic>> trainForecast(
    int clusterId, {
    bool includeSimulated = false,
  }) => postJson(
    '/api/v1/admin/forecast/train',
    body: {'cluster_id': clusterId, 'include_simulated': includeSimulated},
  ).timeout(const Duration(seconds: 130));

  /// `GET /stations`: ACTIVE + verified stations, optionally limited to a
  /// connector (`CCS2`, `Type2`, `CHAdeMO`, `AC_HOME`), a vehicle type
  /// (`CAR`, `MOTORBIKE`) and a radius around ([lat], [lng]).
  Future<List<Map<String, dynamic>>> getStations({
    double? lat,
    double? lng,
    double radiusKm = 25,
    String? connectorType,
    String? vehicleType,
  }) {
    final query = <String, String>{
      if (lat != null && lng != null) ...{
        'lat': '$lat',
        'lng': '$lng',
        'radius_km': '$radiusKm',
      },
      'connector_type': ?connectorType,
      'vehicle_type': ?vehicleType,
    };
    return _getRows(
      query.isEmpty
          ? '/api/v1/stations'
          : '/api/v1/stations?${Uri(queryParameters: query).query}',
    );
  }

  Future<List<Map<String, dynamic>>> getActiveStations() async =>
      (await getStations()).where((row) => row['status'] == 'ACTIVE').toList();

  Future<List<Map<String, dynamic>>> getVehicleModels() =>
      _getRows('/api/v1/vehicle-models');

  Future<List<Map<String, dynamic>>> getVehicles() =>
      _getRows('/api/v1/vehicles');

  Future<Map<String, dynamic>> createVehicle({
    required int modelId,
    required String licensePlate,
    String? nickname,
    double defaultSocTarget = 80.0,
    bool isDefault = false,
  }) => postJson(
    '/api/v1/vehicles',
    body: {
      'model_id': modelId,
      'license_plate': licensePlate,
      if (nickname != null && nickname.isNotEmpty) 'nickname': nickname,
      'default_soc_target': defaultSocTarget,
      'is_default': isDefault,
    },
  );

  Future<Map<String, dynamic>> updateVehicle(
    int vehicleId, {
    int? modelId,
    String? licensePlate,
    String? nickname,
    double? defaultSocTarget,
    bool? isDefault,
  }) {
    final body = <String, dynamic>{};
    if (modelId != null) body['model_id'] = modelId;
    if (licensePlate != null) body['license_plate'] = licensePlate;
    if (nickname != null) body['nickname'] = nickname;
    if (defaultSocTarget != null) body['default_soc_target'] = defaultSocTarget;
    if (isDefault != null) body['is_default'] = isDefault;
    return _writeJson('PATCH', '/api/v1/vehicles/$vehicleId', body);
  }

  Future<Map<String, dynamic>> deleteVehicle(int vehicleId) async {
    final token = _accessToken;
    final response = await _client.delete(
      _uri('/api/v1/vehicles/$vehicleId'),
      headers: _headers,
    );
    return _decodeObject(response, token: token);
  }

  Future<Map<String, dynamic>> updateProfile({
    String? fullName,
    String? phone,
  }) async {
    final body = <String, dynamic>{};
    if (fullName != null) body['full_name'] = fullName;
    if (phone != null) body['phone'] = phone;
    final user = await _writeJson('PATCH', '/api/v1/auth/me', body);
    currentUser = user;
    notifyListeners();
    return user;
  }

  Future<Map<String, dynamic>> changePassword({
    required String currentPassword,
    required String newPassword,
  }) async {
    final version = _sessionVersion;
    final result = await postJson(
      '/api/v1/auth/change-password',
      body: {'current_password': currentPassword, 'new_password': newPassword},
    );
    final token = result['access_token'];
    if (version == _sessionVersion && token is String && token.isNotEmpty) {
      _accessToken = token;
      final prefs = await SharedPreferences.getInstance();
      if (version == _sessionVersion) await prefs.setString(_tokenKey, token);
    }
    return result;
  }

  Future<List<Map<String, dynamic>>> getTariffs({int? clusterId}) => _getRows(
    clusterId == null
        ? '/api/v1/tariffs'
        : '/api/v1/tariffs?cluster_id=$clusterId',
  );

  Future<List<Map<String, dynamic>>> getNotifications() =>
      _getRows('/api/v1/notifications', key: 'notifications');

  Future<Map<String, dynamic>> markNotificationRead(int notificationId) async {
    final token = _accessToken;
    final response = await _client.patch(
      _uri('/api/v1/notifications/$notificationId/read'),
      headers: _headers,
    );
    return _decodeObject(response, token: token);
  }

  /// Opens `GET /notifications/stream` (SSE) and yields each `notification`
  /// event's row, shaped like one item of [getNotifications].
  ///
  /// Browsers' EventSource cannot send `Authorization`, so this reads the
  /// response as an HTTP stream on web and mobile alike. Completing
  /// [abortTrigger] closes the connection. Throws [ApiException] when the
  /// server refuses the stream; the returned stream ends when it closes.
  Future<Stream<Map<String, dynamic>>> openNotificationStream({
    int? lastEventId,
    Future<void>? abortTrigger,
  }) async {
    final token = _accessToken;
    final request = http.AbortableRequest(
      'GET',
      _uri('/api/v1/notifications/stream'),
      abortTrigger: abortTrigger,
    );
    request.headers.addAll({
      ..._headers,
      'Accept': 'text/event-stream',
      'Cache-Control': 'no-cache',
      if (lastEventId != null) 'Last-Event-ID': '$lastEventId',
    });
    final response = await _client.send(request);
    if (response.statusCode >= 400) {
      await _decodeObject(
        await http.Response.fromStream(response),
        token: token,
      );
    }
    return _notificationEvents(response.stream);
  }

  static Stream<Map<String, dynamic>> _notificationEvents(
    Stream<List<int>> bytes,
  ) async* {
    var event = 'message';
    final data = <String>[];
    try {
      await for (final line
          in bytes.transform(utf8.decoder).transform(const LineSplitter())) {
        if (line.isEmpty) {
          if (event == 'notification' && data.isNotEmpty) {
            final row = jsonDecode(data.join('\n'));
            if (row is Map) yield Map<String, dynamic>.from(row);
          }
          event = 'message';
          data.clear();
          continue;
        }
        if (line.startsWith(':')) continue;
        final colon = line.indexOf(':');
        final field = colon < 0 ? line : line.substring(0, colon);
        var value = colon < 0 ? '' : line.substring(colon + 1);
        if (value.startsWith(' ')) value = value.substring(1);
        switch (field) {
          case 'event':
            event = value;
          case 'data':
            data.add(value);
        }
      }
    } on http.RequestAbortedException {
      return;
    }
  }

  Future<List<Map<String, dynamic>>> _getRows(
    String path, {
    String key = 'data',
  }) async {
    final data = (await getJson(path))[key];
    if (data is! List) {
      throw FormatException('Máy chủ không trả danh sách $key hợp lệ.');
    }
    return data
        .whereType<Map>()
        .map((row) => Map<String, dynamic>.from(row))
        .toList();
  }

  Future<Map<String, dynamic>> getStation(int stationId) async {
    final response = await getJson('/api/v1/stations/$stationId');
    final data = response['data'];
    if (data is! Map) {
      throw const FormatException(
        'API chi tiết trạm không trả object data hợp lệ.',
      );
    }
    return Map<String, dynamic>.from(data);
  }

  Future<Map<String, dynamic>> getJson(String path) async {
    final token = _accessToken;
    final response = await _client.get(_uri(path), headers: _headers);
    return _decodeObject(response, token: token);
  }

  /// GET of a non-JSON body (CSV); errors still follow the JSON contract.
  Future<String> getText(String path) async {
    final token = _accessToken;
    final response = await _client.get(
      _uri(path),
      headers: {..._headers, 'Accept': 'text/csv, application/json'},
    );
    if (response.statusCode >= 400) {
      await _decodeObject(response, token: token);
    }
    final bytes = response.bodyBytes;
    final text = utf8.decode(bytes, allowMalformed: true);
    // utf8.decode drops a leading BOM; keep it so Excel reads UTF-8 CSV.
    final hasBom =
        bytes.length >= 3 &&
        bytes[0] == 0xEF &&
        bytes[1] == 0xBB &&
        bytes[2] == 0xBF;
    return hasBom && !text.startsWith('﻿') ? '﻿$text' : text;
  }

  Future<Map<String, dynamic>> postJson(
    String path, {
    required Map<String, dynamic> body,
    bool includeAuthorization = true,
  }) => _writeJson(
    'POST',
    path,
    body,
    includeAuthorization: includeAuthorization,
  );

  Future<Map<String, dynamic>> _writeJson(
    String method,
    String path,
    Map<String, dynamic> body, {
    bool includeAuthorization = true,
  }) async {
    final token = includeAuthorization ? _accessToken : null;
    final headers = <String, String>{
      ..._headers,
      'Content-Type': 'application/json; charset=utf-8',
    };
    if (!includeAuthorization) headers.remove('Authorization');
    final request = http.Request(method, _uri(path));
    request.headers.addAll(headers);
    request.body = jsonEncode(body);
    final response = await http.Response.fromStream(
      await _client.send(request),
    );
    return _decodeObject(response, token: token);
  }

  Uri _uri(String path) =>
      _baseUrl.isEmpty ? Uri.base.resolve(path) : Uri.parse('$_baseUrl$path');

  Future<Map<String, dynamic>> _decodeObject(
    http.Response response, {
    String? token,
  }) async {
    if (response.statusCode == 401 && token != null && token == _accessToken) {
      await logout(expired: true);
    }
    final text = utf8.decode(response.bodyBytes, allowMalformed: true);
    if (response.statusCode >= 400) {
      var detail = text.trim();
      String? code;
      var suggestions = const <Map<String, dynamic>>[];
      try {
        final decoded = jsonDecode(text);
        if (decoded is Map && decoded['detail'] != null) {
          final value = decoded['detail'];
          detail = switch (value) {
            // Shared error contract: {"detail": {"code", "message", ...}}.
            {'message': final String message} => message,
            [Map first, ...] => first['msg'].toString(),
            _ => value.toString(),
          };
          if (value is Map) {
            code = value['code']?.toString();
            final raw = value['suggestions'];
            if (raw is List) {
              suggestions = raw
                  .whereType<Map>()
                  .map(Map<String, dynamic>.from)
                  .toList();
            }
          }
        }
      } on FormatException {
        // Keep a non-JSON error body so the screen can show the server message.
      }
      throw ApiException(
        response.statusCode,
        detail.isEmpty ? 'Yêu cầu API thất bại.' : detail,
        code: code,
        suggestions: suggestions,
      );
    }
    if (text.trim().isEmpty) return <String, dynamic>{};
    final decoded = jsonDecode(text);
    if (decoded is! Map<String, dynamic>) {
      throw const FormatException(
        'API trả dữ liệu không đúng định dạng JSON object.',
      );
    }
    return decoded;
  }
}

final apiClient = ApiClient();

Future<Map<String, dynamic>> submitBooking({
  required int userId,
  required int vehicleId,
  required int stationId,
  required String arrivalTime,
  required String departureTime,
  required double socNow,
  required double socTarget,
  required String idempotencyKey,
  bool hourlyRounding = false,
}) => apiClient.submitBooking(
  userId: userId,
  vehicleId: vehicleId,
  stationId: stationId,
  arrivalTime: arrivalTime,
  departureTime: departureTime,
  socNow: socNow,
  socTarget: socTarget,
  idempotencyKey: idempotencyKey,
  hourlyRounding: hourlyRounding,
);
