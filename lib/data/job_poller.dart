import 'dart:async';
import 'dart:math';

import 'api.dart';
import 'charging_time.dart';

/// Why [JobPoller] stopped without a schedule.
enum JobStop {
  /// `FAILED` with no `retry_at`: the server gave up; the request stays open.
  failed,

  /// 403/404: the job is not (or no longer) visible to this user.
  rejected,

  /// The polling budget was spent while the job was still queued/running.
  timedOut,
}

/// Follows `GET /jobs/{id}` after a `202` (booking or walk-in) with the
/// ticket 10 backoff 0,5 s → 1 s → 2 s → 4 s → 5 s, until the job is
/// COMPLETED, finally FAILED, rejected, or [budget] of waiting is spent.
class JobPoller {
  JobPoller({
    required this.api,
    required this.jobId,
    required this.onCompleted,
    required this.onStopped,
    required this.onProgress,
    this.budget = const Duration(minutes: 2),
  });

  static const delays = [
    Duration(milliseconds: 500),
    Duration(seconds: 1),
    Duration(seconds: 2),
    Duration(seconds: 4),
    Duration(seconds: 5),
  ];

  final ApiClient api;
  final int jobId;
  final Duration budget;

  /// The schedule can be read; `request_id` of the job when it has one.
  final void Function(int? requestId) onCompleted;

  /// Polling ended without a schedule; [message] is the server's reason
  /// (null when timed out).
  final void Function(JobStop reason, String? message) onStopped;

  /// Still waiting. [status] is the job status (null when it could not be
  /// read); [notice] explains a retry or a connection problem, else null.
  final void Function(String? status, String? notice) onProgress;

  Timer? _timer;
  int _attempt = 0;
  Duration _waited = Duration.zero;
  bool _done = false;

  void start() => _schedule();

  void cancel() {
    _done = true;
    _timer?.cancel();
  }

  void _stop(JobStop reason, String? message) {
    cancel();
    onStopped(reason, message);
  }

  void _schedule() {
    if (_done) return;
    if (_waited >= budget) {
      _stop(JobStop.timedOut, null);
      return;
    }
    final delay = delays[min(_attempt, delays.length - 1)];
    _attempt++;
    _waited += delay;
    _timer = Timer(delay, _poll);
  }

  static String _message(ApiException error) =>
      error.code != null ? error.message : error.userMessage;

  Future<void> _poll() async {
    try {
      final job = await api.getJob(jobId);
      if (_done) return;
      final status = job['status']?.toString();
      final error = job['error'];
      final errorMessage = error is Map ? error['message']?.toString() : null;
      if (status == 'COMPLETED') {
        cancel();
        onCompleted((job['request_id'] as num?)?.toInt());
        return;
      }
      if (status == 'FAILED' && job['retry_at'] == null) {
        _stop(JobStop.failed, errorMessage);
        return;
      }
      final retryAt = DateTime.tryParse(job['retry_at']?.toString() ?? '');
      onProgress(
        status,
        status == 'FAILED'
            ? '${errorMessage ?? 'Bộ lập lịch tạm lỗi.'}'
                  '${retryAt == null ? '' : ' Máy chủ sẽ thử lại lúc ${formatVietnamTime(retryAt)}.'}'
            : null,
      );
    } on ApiException catch (error) {
      if (_done) return;
      if (error.statusCode == 404 || error.statusCode == 403) {
        _stop(JobStop.rejected, _message(error));
        return;
      }
      onProgress(
        null,
        'Chưa đọc được trạng thái, đang thử lại… (${_message(error)})',
      );
    } catch (_) {
      if (_done) return;
      onProgress(null, 'Mất kết nối tới máy chủ, đang thử lại…');
    }
    _schedule();
  }
}
