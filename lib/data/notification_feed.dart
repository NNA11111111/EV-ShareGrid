import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import 'api.dart';

enum NotificationFeedMode {
  /// Not running: stopped, hidden or signed out.
  idle,

  /// Receiving pushes over `GET /notifications/stream`.
  live,

  /// The stream failed; polling `GET /notifications` with backoff.
  polling,
}

/// The signed-in user's inbox, kept current while a screen shows it.
///
/// [start] loads the inbox and opens the SSE stream. When the stream cannot
/// open or drops, the feed polls the inbox after [pollDelays] (15 s, 30 s,
/// 1 phút, then every 2 phút) and retries the stream on each tick, resuming
/// from the last `notif_id` it has seen. [stop] (screen hidden) and [dispose]
/// cancel the timer and close the connection.
class NotificationFeed extends ChangeNotifier {
  NotificationFeed(this._api);

  static const pollDelays = [
    Duration(seconds: 15),
    Duration(seconds: 30),
    Duration(minutes: 1),
    Duration(minutes: 2),
  ];

  final ApiClient _api;
  final _byId = <int, Map<String, dynamic>>{};
  var _mode = NotificationFeedMode.idle;
  var _generation = 0;
  var _failures = 0;
  var _loaded = false;
  var _disposed = false;
  Object? _error;
  Timer? _timer;
  Completer<void>? _abort;
  StreamSubscription<Map<String, dynamic>>? _subscription;

  NotificationFeedMode get mode => _mode;

  /// Whether the inbox has loaded at least once.
  bool get loaded => _loaded;

  /// The last inbox load failure, cleared by a later success.
  Object? get error => _error;

  /// Newest first.
  List<Map<String, dynamic>> get items {
    final ids = _byId.keys.toList()..sort((a, b) => b.compareTo(a));
    return [for (final id in ids) _byId[id]!];
  }

  int get unreadCount =>
      _byId.values.where((row) => row['read_at'] == null).length;

  int? get _lastId => _byId.isEmpty ? null : _byId.keys.reduce(math.max);

  void start() {
    if (_mode != NotificationFeedMode.idle || _api.accessToken == null) return;
    final generation = ++_generation;
    _failures = 0;
    _setMode(NotificationFeedMode.polling);
    unawaited(_tick(generation));
  }

  void stop() {
    _generation++;
    _close();
    _setMode(NotificationFeedMode.idle);
  }

  /// Reloads the inbox now (e.g. a retry button).
  Future<void> refresh() async {
    try {
      final rows = await _api.getNotifications();
      _loaded = true;
      _error = null;
      rows.forEach(_upsert);
    } catch (error) {
      _error = error;
    }
    if (!_disposed) notifyListeners();
  }

  Future<void> markRead(int notifId) async {
    final result = await _api.markNotificationRead(notifId);
    final row = _byId[notifId];
    if (row == null || _disposed) return;
    _byId[notifId] = {
      ...row,
      'read_at': result['read_at'] ?? DateTime.now().toIso8601String(),
    };
    notifyListeners();
  }

  Future<void> _tick(int generation) async {
    if (_api.accessToken == null) return stop();
    await refresh();
    if (generation != _generation) return;
    final abort = Completer<void>();
    try {
      final events = await _api.openNotificationStream(
        lastEventId: _lastId,
        abortTrigger: abort.future,
      );
      if (generation != _generation) {
        abort.complete();
        return;
      }
      _abort = abort;
      _failures = 0;
      _subscription = events.listen(
        (row) {
          _upsert(row);
          notifyListeners();
        },
        onError: (Object _) => _fallBack(generation),
        onDone: () => _fallBack(generation),
        cancelOnError: true,
      );
      _setMode(NotificationFeedMode.live);
    } catch (_) {
      if (!abort.isCompleted) abort.complete();
      _fallBack(generation);
    }
  }

  void _fallBack(int generation) {
    if (generation != _generation) return;
    _close();
    _setMode(NotificationFeedMode.polling);
    final delay = pollDelays[_failures.clamp(0, pollDelays.length - 1)];
    _failures++;
    _timer = Timer(delay, () => _tick(generation));
  }

  void _close() {
    _timer?.cancel();
    _timer = null;
    unawaited(_subscription?.cancel());
    _subscription = null;
    if (_abort case final abort? when !abort.isCompleted) abort.complete();
    _abort = null;
  }

  void _upsert(Map<String, dynamic> row) {
    final id = (row['notif_id'] as num?)?.toInt();
    if (id != null) _byId[id] = row;
  }

  void _setMode(NotificationFeedMode mode) {
    if (_mode == mode || _disposed) return;
    _mode = mode;
    notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _generation++;
    _close();
    super.dispose();
  }
}
