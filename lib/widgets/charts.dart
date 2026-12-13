import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../data/models.dart';
import '../theme.dart';

TextPainter _tp(
  String t, {
  double size = 10,
  Color color = AppColors.muted,
  FontWeight weight = FontWeight.w500,
}) => TextPainter(
  text: TextSpan(
    text: t,
    style: TextStyle(fontSize: size, color: color, fontWeight: weight),
  ),
  textDirection: TextDirection.ltr,
)..layout();

void _text(
  Canvas c,
  String t,
  Offset at, {
  double size = 10,
  Color color = AppColors.muted,
  FontWeight weight = FontWeight.w500,
  double anchor = .5, // 0 = trái, .5 = giữa, 1 = phải
}) {
  final tp = _tp(t, size: size, color: color, weight: weight);
  tp.paint(c, Offset(at.dx - tp.width * anchor, at.dy - tp.height / 2));
}

/// Dải biểu giá 24 ô (mỗi ô 1 giờ) + nhãn 0h/6h/12h/18h/24h.
class TariffStrip extends StatelessWidget {
  const TariffStrip({
    super.key,
    this.height = 30,
    this.highlightHour,
    this.tariffs,
  });

  final double height;
  final int? highlightHour;
  final List<Map<String, dynamic>>? tariffs;

  Color _tierColor(int h) {
    if (tariffs != null && h < tariffs!.length) {
      final tier = tariffs![h]['tariff_tier']?.toString().toUpperCase();
      if (tier != null) {
        if (tier.contains('OFF')) return AppColors.offPeak;
        if (tier.contains('PEAK')) return AppColors.peak;
        return AppColors.normal;
      }
    }
    // Chưa có biểu giá từ máy chủ: ô trung tính, không đoán khung giờ.
    return AppColors.border;
  }

  @override
  Widget build(BuildContext context) {
    return Semantics(
      label: tariffs == null
          ? 'Chưa có biểu giá theo giờ'
          : 'Biểu giá theo giờ từ máy chủ',
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          ClipRRect(
            borderRadius: BorderRadius.circular(8),
            child: SizedBox(
              height: height,
              child: Row(
                children: [
                  for (var h = 0; h < 24; h++) ...[
                    if (h > 0) const SizedBox(width: 2),
                    Expanded(
                      child: Container(
                        decoration: BoxDecoration(
                          color: _tierColor(h),
                          border: h == highlightHour
                              ? Border.all(color: AppColors.navy, width: 2)
                              : null,
                          borderRadius: BorderRadius.circular(2),
                        ),
                      ),
                    ),
                  ],
                ],
              ),
            ),
          ),
          const SizedBox(height: 6),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              for (final l in ['0h', '6h', '12h', '18h', '24h'])
                Text(l, style: AppFonts.body(size: 11, color: AppColors.muted)),
            ],
          ),
        ],
      ),
    );
  }
}

/// Lịch theo slot 15 phút: cột kW mỗi slot + dải giá ở chân.
///
/// Dải giá chỉ vẽ từ [tariffBands] do màn gọi truyền vào (lấy từ máy chủ);
/// khoảng không có dữ liệu giá để trống, không đoán khung giờ.
class SlotScheduleChart extends StatelessWidget {
  const SlotScheduleChart({
    super.key,
    required this.slots,
    this.from = 8,
    this.to = 17.5,
    this.maxKw = 11,
    this.height = 160,
    this.highlightUntil,
    this.tariffBands = const [],
  });
  final List<ScheduleSlot> slots;
  final double from;
  final double to;
  final double maxKw;
  final double height;

  /// Slot trước mốc này vẽ đậm hơn (đã sạc / bị khoá).
  final double? highlightUntil;

  /// Khung giá theo giờ trên cùng trục với [slots] (ví dụ 22.5 = 22:30).
  final List<TariffWindow> tariffBands;

  @override
  Widget build(BuildContext context) => Semantics(
    label: 'Biểu đồ cột công suất theo slot 15 phút',
    child: SizedBox(
      height: height,
      child: CustomPaint(size: Size.infinite, painter: _SlotPainter(this)),
    ),
  );
}

class _SlotPainter extends CustomPainter {
  _SlotPainter(this.c);
  final SlotScheduleChart c;

  @override
  void paint(Canvas canvas, Size size) {
    const left = 30.0, bottom = 36.0, top = 12.0;
    final w = size.width - left - 4;
    final h = size.height - bottom - top;
    final span = math.max(0.25, c.to - c.from);
    double x(double hour) => left + (hour - c.from) / span * w;
    double y(double kw) => top + h - kw / c.maxKw * h;

    final grid = Paint()..color = AppColors.grid;
    for (final v in [c.maxKw / 2, c.maxKw]) {
      canvas.drawLine(Offset(left, y(v)), Offset(left + w, y(v)), grid);
      _text(
        canvas,
        vnDec(v, v % 1 == 0 ? 0 : 1),
        Offset(left - 5, y(v)),
        anchor: 1,
      );
    }
    canvas.drawLine(
      Offset(left, top + h),
      Offset(left + w, top + h),
      Paint()..color = AppColors.axis,
    );

    final slotW = w / (span * 4);
    for (final s in c.slots) {
      final locked = c.highlightUntil != null && s.start < c.highlightUntil!;
      canvas.drawRRect(
        RRect.fromRectAndRadius(
          Rect.fromLTWH(
            x(s.start) + .6,
            y(s.kw),
            slotW - 1.2,
            top + h - y(s.kw),
          ),
          const Radius.circular(2),
        ),
        Paint()..color = locked ? AppColors.blue800 : AppColors.blue,
      );
    }

    // Dải giá ở chân biểu đồ.
    if (c.tariffBands.isNotEmpty) {
      final bandY = top + h + 8;
      for (final win in c.tariffBands) {
        final a = math.max(win.start, c.from), b = math.min(win.end, c.to);
        if (b <= a) continue;
        canvas.drawRRect(
          RRect.fromRectAndRadius(
            Rect.fromLTRB(x(a) + .5, bandY, x(b) - .5, bandY + 8),
            const Radius.circular(2),
          ),
          Paint()
            ..color = switch (win.band) {
              TariffBand.peak => AppColors.peak,
              TariffBand.offPeak => AppColors.offPeak,
              TariffBand.normal => AppColors.normal,
            },
        );
      }
    }
    for (var hr = c.from.ceil(); hr <= c.to; hr += 2) {
      _text(canvas, '${hr % 24}h', Offset(x(hr.toDouble()), size.height - 8));
    }
  }

  @override
  bool shouldRepaint(_SlotPainter old) => true;
}

/// Một chuỗi số cho biểu đồ đường.
class LineSeries {
  const LineSeries(
    this.values, {
    required this.color,
    this.label = '',
    this.dashed = false,
    this.startIndex = 0,
    this.area = false,
    this.dots = false,
  });
  final List<double> values;
  final Color color;
  final String label;
  final bool dashed;
  final int startIndex;
  final bool area;
  final bool dots;
}

/// Biểu đồ đường tổng quát (hỗ trợ trục log, đường ngưỡng).
class LineChart extends StatelessWidget {
  const LineChart({
    super.key,
    required this.series,
    required this.xLabels,
    this.height = 200,
    this.maxY,
    this.minY = 0,
    this.log = false,
    this.yTicks,
    this.threshold,
    this.thresholdLabel,
    this.yFormat,
    this.semantics = 'Biểu đồ đường',
    this.dividerAt,
    this.dividerLabel,
  });
  final List<LineSeries> series;
  final List<String> xLabels;
  final double height;
  final double? maxY;
  final double minY;
  final bool log;
  final List<double>? yTicks;
  final double? threshold;
  final String? thresholdLabel;
  final String Function(double)? yFormat;
  final String semantics;
  final double? dividerAt;
  final String? dividerLabel;

  @override
  Widget build(BuildContext context) => Semantics(
    label: semantics,
    child: SizedBox(
      height: height,
      child: CustomPaint(size: Size.infinite, painter: _LinePainter(this)),
    ),
  );
}

class _LinePainter extends CustomPainter {
  _LinePainter(this.c);
  final LineChart c;

  @override
  void paint(Canvas canvas, Size size) {
    const left = 40.0, bottom = 22.0, top = 12.0, right = 8.0;
    final w = size.width - left - right;
    final h = size.height - bottom - top;
    final n = c.xLabels.length;
    final maxV =
        c.maxY ??
        c.series.expand((s) => s.values).fold<double>(0, math.max) * 1.1;
    double tr(double v) => c.log ? math.log(math.max(v, 1e-3)) / math.ln10 : v;
    final lo = tr(c.log ? math.max(c.minY, 1e-3) : c.minY), hi = tr(maxV);
    double x(num i) => left + (n <= 1 ? 0 : i / (n - 1) * w);
    double y(double v) => top + h - (tr(v) - lo) / (hi - lo) * h;

    final ticks =
        c.yTicks ??
        [for (var i = 0; i <= 4; i++) c.minY + (maxV - c.minY) * i / 4];
    final grid = Paint()..color = AppColors.grid;
    for (final t in ticks) {
      canvas.drawLine(Offset(left, y(t)), Offset(left + w, y(t)), grid);
      _text(
        canvas,
        c.yFormat?.call(t) ?? vnDec(t, t % 1 == 0 ? 0 : 1),
        Offset(left - 6, y(t)),
        anchor: 1,
      );
    }
    canvas.drawLine(
      Offset(left, top + h),
      Offset(left + w, top + h),
      Paint()..color = AppColors.axis,
    );
    final every = (n / 7).ceil();
    for (var i = 0; i < n; i += every) {
      _text(canvas, c.xLabels[i], Offset(x(i), size.height - 8));
    }

    if (c.dividerAt != null) {
      final dx = x(c.dividerAt!);
      final p = Paint()
        ..color = AppColors.axis
        ..strokeWidth = 1;
      for (var yy = top; yy < top + h; yy += 6) {
        canvas.drawLine(Offset(dx, yy), Offset(dx, yy + 3), p);
      }
      if (c.dividerLabel != null) {
        _text(canvas, c.dividerLabel!, Offset(dx + 4, top + 2), anchor: 0);
      }
    }

    if (c.threshold != null) {
      final ty = y(c.threshold!);
      final p = Paint()
        ..color = AppColors.red
        ..strokeWidth = 1.5;
      for (var xx = left; xx < left + w; xx += 8) {
        canvas.drawLine(
          Offset(xx, ty),
          Offset(math.min(xx + 4, left + w), ty),
          p,
        );
      }
      if (c.thresholdLabel != null) {
        _text(
          canvas,
          c.thresholdLabel!,
          Offset(left + w, ty - 9),
          anchor: 1,
          color: AppColors.red,
          weight: FontWeight.w700,
        );
      }
    }

    for (final s in c.series) {
      final path = Path();
      for (var i = 0; i < s.values.length; i++) {
        final p = Offset(x(i + s.startIndex), y(s.values[i]));
        i == 0 ? path.moveTo(p.dx, p.dy) : path.lineTo(p.dx, p.dy);
      }
      if (s.area && s.values.isNotEmpty) {
        final area = Path.from(path)
          ..lineTo(x(s.values.length - 1 + s.startIndex), top + h)
          ..lineTo(x(s.startIndex), top + h)
          ..close();
        canvas.drawPath(area, Paint()..color = s.color.withValues(alpha: .12));
      }
      final paint = Paint()
        ..color = s.color
        ..style = PaintingStyle.stroke
        ..strokeWidth = 2.4
        ..strokeJoin = StrokeJoin.round
        ..strokeCap = StrokeCap.round;
      if (s.dashed) {
        for (final m in path.computeMetrics()) {
          for (var d = 0.0; d < m.length; d += 10) {
            canvas.drawPath(m.extractPath(d, math.min(d + 6, m.length)), paint);
          }
        }
      } else {
        canvas.drawPath(path, paint);
      }
      if (s.dots) {
        for (var i = 0; i < s.values.length; i++) {
          final p = Offset(x(i + s.startIndex), y(s.values[i]));
          canvas.drawCircle(p, 3.5, Paint()..color = Colors.white);
          canvas.drawCircle(
            p,
            3.5,
            Paint()
              ..color = s.color
              ..style = PaintingStyle.stroke
              ..strokeWidth = 2,
          );
        }
      }
    }
  }

  @override
  bool shouldRepaint(_LinePainter old) => true;
}
