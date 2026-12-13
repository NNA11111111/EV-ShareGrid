import 'dart:async';
import 'dart:convert';

import 'package:ev_sharegrid/data/api.dart';
import 'package:ev_sharegrid/data/notification_feed.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

Map<String, dynamic> _row(int id, {String? readAt}) => {
  'notif_id': id,
  'request_id': 31,
  'type': 'SCHEDULE_CHANGED',
  'title': 'Lịch sạc đã thay đổi',
  'body': 'Thông báo $id',
  'channel': 'APP_PUSH',
  'created_at': '2026-12-10T17:20:00.123+07:00',
  'read_at': readAt,
  'payload': null,
};

String _event(Map<String, dynamic> row) =>
    'id: ${row['notif_id']}\nevent: notification\ndata: ${jsonEncode(row)}\n\n';

/// Fake backend: `GET /notifications` returns [inbox]; each stream request
/// pops the next entry of [streams] (a status code, or an open SSE body).
class _Backend {
  final inbox = <Map<String, dynamic>>[];
  final streams = <Object>[];
  final calls = <String>[];
  final streamRequests = <http.BaseRequest>[];
  final aborted = <int>[];
  bool abortWithError = false;
  StreamController<List<int>>? live;

  late final client = ApiClient(
    baseUrl: 'https://api.example.test',
    client: MockClient.streaming((request, body) async {
      final path = request.url.path;
      calls.add('${request.method} $path');
      if (path == '/api/v1/auth/login') {
        return _json(200, {'access_token': 'fixture'});
      }
      if (path == '/api/v1/auth/me') {
        return _json(200, {'user_id': 3, 'role': 'USER'});
      }
      if (path == '/api/v1/notifications') {
        return _json(200, {'count': inbox.length, 'notifications': inbox});
      }
      if (request.method == 'PATCH' && path.endsWith('/read')) {
        return _json(200, {'notification_id': 6, 'read_at': 'now'});
      }
      if (path == '/api/v1/notifications/stream') {
        streamRequests.add(request);
        final next = streams.isEmpty ? 503 : streams.removeAt(0);
        if (next is int) return _json(next, {'detail': 'stream down'});
        final controller = StreamController<List<int>>();
        live = controller;
        final index = streamRequests.length - 1;
        if (request is http.Abortable) {
          unawaited(
            request.abortTrigger?.then((_) {
              aborted.add(index);
              if (abortWithError) {
                controller.addError(http.RequestAbortedException(request.url));
              }
              controller.close();
            }),
          );
        }
        controller.add(utf8.encode(next as String));
        return http.StreamedResponse(
          controller.stream,
          200,
          headers: {'content-type': 'text/event-stream'},
        );
      }
      throw StateError('Unexpected ${request.method} $path');
    }),
  );

  static http.StreamedResponse _json(int code, Object body) =>
      http.StreamedResponse(
        Stream.value(utf8.encode(jsonEncode(body))),
        code,
        headers: {'content-type': 'application/json'},
      );

  Future<ApiClient> signIn() async {
    await client.login(email: 'user@example.test', password: 'fixture');
    return client;
  }
}

void main() {
  test('luồng SSE gửi Bearer + Last-Event-ID và trả từng thông báo', () async {
    final backend = _Backend()..streams.add('retry: 3000\n\n');
    final api = await backend.signIn();

    final stream = await api.openNotificationStream(lastEventId: 56);
    final received = <Map<String, dynamic>>[];
    final done = stream.forEach(received.add);
    final row = _row(57);
    final text = '${_event(row)}: ping\n\n${_event(_row(58))}';
    // Chunks split mid-line, the way a proxy may flush them.
    backend.live!
      ..add(utf8.encode(text.substring(0, 20)))
      ..add(utf8.encode(text.substring(20)));
    await backend.live!.close();
    await done;

    final request = backend.streamRequests.single;
    expect(request.headers['Authorization'], 'Bearer fixture');
    expect(request.headers['Last-Event-ID'], '56');
    expect(received.map((r) => r['notif_id']), [57, 58]);
    expect(received.first, row);
  });

  test('luồng SSE bị hủy chủ động thì kết thúc êm, không ném lỗi', () async {
    final backend = _Backend()..streams.add(_event(_row(57)));
    final api = await backend.signIn();

    final stream = await api.openNotificationStream();
    final received = <Map<String, dynamic>>[];
    final done = stream.forEach(received.add);
    await pumpEventQueue();
    backend.live!.addError(
      http.RequestAbortedException(Uri.parse('https://api.example.test')),
    );

    await expectLater(done, completes);
    expect(received.map((r) => r['notif_id']), [57]);
  });

  test('luồng SSE lỗi HTTP ném ApiException', () async {
    final backend = _Backend()..streams.add(503);
    final api = await backend.signIn();

    await expectLater(
      api.openNotificationStream(),
      throwsA(isA<ApiException>().having((e) => e.statusCode, 'code', 503)),
    );
  });

  int streamCount(_Backend backend) =>
      backend.calls.where((c) => c.endsWith('/stream')).length;
  int listCount(_Backend backend) =>
      backend.calls.where((c) => c == 'GET /api/v1/notifications').length;

  testWidgets('SSE lỗi thì poll với backoff 15s → 30s → 1 phút → 2 phút', (
    tester,
  ) async {
    final backend = _Backend()..inbox.add(_row(5));
    final api = await tester.runAsync(backend.signIn);
    final feed = NotificationFeed(api!)..start();
    await tester.pump();

    expect(feed.mode, NotificationFeedMode.polling);
    expect(feed.items.map((r) => r['notif_id']), [5]);
    expect((listCount(backend), streamCount(backend)), (1, 1));

    // Each tick polls the inbox, then retries the stream once.
    for (final (seconds, ticks) in [(15, 2), (30, 3), (60, 4), (120, 5)]) {
      await tester.pump(Duration(seconds: seconds - 1));
      expect(listCount(backend), ticks - 1, reason: 'before ${seconds}s');
      await tester.pump(const Duration(seconds: 1));
      expect(listCount(backend), ticks, reason: 'at ${seconds}s');
      expect(streamCount(backend), ticks);
    }
    // Capped at 2 minutes.
    await tester.pump(const Duration(seconds: 119));
    expect(listCount(backend), 5);
    await tester.pump(const Duration(seconds: 1));
    expect(listCount(backend), 6);
    feed.dispose();
  });

  testWidgets('SSE nối lại thì về live, nhận thông báo đẩy, backoff reset', (
    tester,
  ) async {
    final backend = _Backend()
      ..inbox.add(_row(5))
      ..streams.addAll([503, 503, '']);
    final api = await tester.runAsync(backend.signIn);
    final feed = NotificationFeed(api!)..start();
    await tester.pump();
    await tester.pump(const Duration(seconds: 15));
    expect(feed.mode, NotificationFeedMode.polling);
    backend.inbox.insert(0, _row(6));
    await tester.pump(const Duration(seconds: 30));

    expect(feed.mode, NotificationFeedMode.live);
    expect(feed.items.map((r) => r['notif_id']), [6, 5]);
    expect(feed.unreadCount, 2);
    // Reconnects ask the server to replay what was missed.
    expect(backend.streamRequests.last.headers['Last-Event-ID'], '6');

    backend.live!.add(utf8.encode(_event(_row(7))));
    await tester.pump();
    expect(feed.items.map((r) => r['notif_id']), [7, 6, 5]);
    expect(feed.unreadCount, 3);

    // The stream drops again: the next poll is 15 s away, not 2 min.
    await backend.live!.close();
    await tester.pump();
    expect(feed.mode, NotificationFeedMode.polling);
    final before = listCount(backend);
    await tester.pump(const Duration(seconds: 15));
    expect(listCount(backend), before + 1);
    feed.dispose();
  });

  testWidgets('stop/dispose hủy hẹn giờ và đóng luồng', (tester) async {
    final backend = _Backend()..streams.add('');
    final api = await tester.runAsync(backend.signIn);
    final feed = NotificationFeed(api!)..start();
    await tester.pump();
    expect(feed.mode, NotificationFeedMode.live);

    feed.dispose();
    await tester.pump();
    expect(backend.aborted, [0]);
    final calls = backend.calls.length;
    await tester.pump(const Duration(minutes: 10));
    expect(backend.calls.length, calls);
  });

  testWidgets('stop ngắt luồng: lỗi RequestAborted không bị lộ ra ngoài', (
    tester,
  ) async {
    final backend = _Backend()
      ..abortWithError = true
      ..streams.add('');
    final api = await tester.runAsync(backend.signIn);
    final feed = NotificationFeed(api!)..start();
    await tester.pump();
    expect(feed.mode, NotificationFeedMode.live);

    feed.stop();
    await tester.pump();
    expect(backend.aborted, [0]);
    expect(feed.mode, NotificationFeedMode.idle);
    feed.dispose();
  });

  testWidgets('dừng khi bị ẩn, chạy lại khi hiện', (tester) async {
    final backend = _Backend()..streams.addAll(['', '']);
    final api = await tester.runAsync(backend.signIn);
    final feed = NotificationFeed(api!)..start();
    await tester.pump();

    feed.stop();
    await tester.pump();
    expect(feed.mode, NotificationFeedMode.idle);
    expect(backend.aborted, [0]);
    final calls = backend.calls.length;
    await tester.pump(const Duration(minutes: 5));
    expect(backend.calls.length, calls);

    feed.start();
    await tester.pump();
    expect(feed.mode, NotificationFeedMode.live);
    expect(streamCount(backend), 2);
    feed.dispose();
  });

  testWidgets('đánh dấu đã đọc giảm badge', (tester) async {
    final backend = _Backend()..inbox.addAll([_row(6), _row(5)]);
    final api = await tester.runAsync(backend.signIn);
    final feed = NotificationFeed(api!)..start();
    await tester.pump();
    expect(feed.unreadCount, 2);

    backend.inbox[0] = _row(6, readAt: '2026-12-10T17:30:00+07:00');
    await feed.markRead(6);
    expect(feed.unreadCount, 1);
    feed.dispose();
  });

  testWidgets('chưa đăng nhập thì không gọi API', (tester) async {
    final backend = _Backend();
    final feed = NotificationFeed(backend.client)..start();
    await tester.pump(const Duration(minutes: 3));
    expect(backend.calls, isEmpty);
    expect(feed.mode, NotificationFeedMode.idle);
    feed.dispose();
  });
}
