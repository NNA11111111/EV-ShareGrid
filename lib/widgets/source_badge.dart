import 'package:flutter/material.dart';

import '../theme.dart';
import 'common.dart';

/// Nhãn nguồn của một thông số (EV-A02, migration 340): phân biệt giá trị
/// xác nhận, niêm yết, giả định, mô phỏng và cấu hình.
///
/// Nhận mã từ `charging_station.field_sources`, `port.source_type` hoặc
/// `grid_cluster.grid_limit_source`. Mã lạ hoặc trống thì không vẽ gì.
class SourceBadge extends StatelessWidget {
  const SourceBadge(this.code, {super.key});

  final Object? code;

  static String? labelOf(Object? code) => switch ('$code') {
    'TAI_CHO' || 'NHA_VAN_HANH' || 'REAL' => 'Xác nhận',
    'NIEM_YET' || 'SURVEY' => 'Niêm yết',
    'ASSUMED' => 'Giả định',
    'SIMULATED' => 'Mô phỏng',
    'CONFIG' => 'Cấu hình',
    'KHONG_RO' => 'Chưa rõ',
    'CHU_TRAM_KHAI' => 'Chủ trạm khai',
    _ => null,
  };

  @override
  Widget build(BuildContext context) {
    final label = labelOf(code);
    if (label == null) return const SizedBox.shrink();
    final (bg, fg) = switch (label) {
      'Xác nhận' => (AppColors.successBg, AppColors.success),
      'Niêm yết' => (AppColors.sky200, AppColors.skyInk),
      'Giả định' || 'Mô phỏng' => (AppColors.warningBg, AppColors.warning),
      _ => (AppColors.bg, AppColors.muted),
    };
    return Pill(
      label,
      bg: bg,
      fg: fg,
      radius: 6,
      size: 11,
      padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 3),
    );
  }
}

/// Một thông số kèm nhãn nguồn, ví dụ "Trần trạm 80 kW [Giả định]".
class SourcedValue extends StatelessWidget {
  const SourcedValue(this.text, this.code, {super.key});

  final String text;
  final Object? code;

  @override
  Widget build(BuildContext context) => Wrap(
    spacing: 4,
    runSpacing: 2,
    crossAxisAlignment: WrapCrossAlignment.center,
    children: [MutedText(text), SourceBadge(code)],
  );
}

/// Các thông số chính của một trạm kèm nhãn nguồn lấy từ `field_sources`.
class StationSources extends StatelessWidget {
  const StationSources(this.station, {super.key});

  final Map<String, dynamic> station;

  @override
  Widget build(BuildContext context) {
    final raw = station['field_sources'];
    final sources = raw is Map ? raw : const {};
    if (sources.isEmpty) return const SizedBox.shrink();
    final open24h = station['is_24h'];
    final verified = station['verified'] == true;
    Object? source(String key) {
      final code = sources[key];
      return !verified && code == 'NHA_VAN_HANH' ? 'CHU_TRAM_KHAI' : code;
    }

    final ports = station['ports'];
    final portCount = ports is List ? ports.length : station['port_count'];
    final activePorts = ports is List
        ? ports.whereType<Map>().where((p) => p['status'] == 'ACTIVE').length
        : station['active_port_count'];
    final located = station['lat'] != null && station['lng'] != null;
    return Wrap(
      spacing: 12,
      runSpacing: 4,
      children: [
        SourcedValue(
          'Trần trạm ${station['station_power_kw']} kW',
          source('station_power_kw'),
        ),
        if (open24h != null)
          SourcedValue(
            open24h == true
                ? 'Mở 24h'
                : 'Mở ${station['open_time']}–${station['close_time']}',
            source('open_hours'),
          ),
        if (portCount != null)
          SourcedValue(
            'Cổng: $portCount'
            '${activePorts != null && activePorts != portCount ? ' ($activePorts hoạt động)' : ''}',
            source('ports'),
          ),
        if (located)
          SourcedValue('Tọa độ', source('coordinates'))
        else
          const MutedText('Tọa độ: chưa có'),
        if (verified) SourcedValue('Đã duyệt', sources['verified']),
      ],
    );
  }
}
