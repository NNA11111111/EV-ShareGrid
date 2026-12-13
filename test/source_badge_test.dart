import 'package:ev_sharegrid/widgets/source_badge.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

Widget _wrap(Widget child) => MaterialApp(home: Scaffold(body: child));

void main() {
  test('mã nguồn ánh xạ đúng bốn nhãn và nhãn cấu hình', () {
    expect(SourceBadge.labelOf('TAI_CHO'), 'Xác nhận');
    expect(SourceBadge.labelOf('NHA_VAN_HANH'), 'Xác nhận');
    expect(SourceBadge.labelOf('REAL'), 'Xác nhận');
    expect(SourceBadge.labelOf('NIEM_YET'), 'Niêm yết');
    expect(SourceBadge.labelOf('ASSUMED'), 'Giả định');
    expect(SourceBadge.labelOf('SIMULATED'), 'Mô phỏng');
    expect(SourceBadge.labelOf('CONFIG'), 'Cấu hình');
    expect(SourceBadge.labelOf(null), isNull);
    expect(SourceBadge.labelOf('LA'), isNull);
  });

  testWidgets('thông số trạm hiện kèm nhãn nguồn', (tester) async {
    await tester.pumpWidget(
      _wrap(
        const StationSources({
          'station_power_kw': 80,
          'is_24h': false,
          'open_time': '06:00',
          'close_time': '22:00',
          'verified': true,
          'field_sources': {
            'station_power_kw': 'ASSUMED',
            'open_hours': 'NIEM_YET',
            'ports': 'SIMULATED',
            'coordinates': 'NIEM_YET',
            'verified': 'SIMULATED',
          },
        }),
      ),
    );
    expect(find.text('Trần trạm 80 kW'), findsOneWidget);
    expect(find.text('Mở 06:00–22:00'), findsOneWidget);
    expect(find.text('Giả định'), findsOneWidget);
    expect(find.text('Niêm yết'), findsNWidgets(2));
    expect(find.text('Mô phỏng'), findsNWidgets(2));
  });

  testWidgets('trạm chưa có nhãn nguồn không vẽ gì', (tester) async {
    await tester.pumpWidget(_wrap(const StationSources({'field_sources': {}})));
    expect(find.byType(SourcedValue), findsNothing);
  });

  testWidgets('trần cụm hiện nhãn Cấu hình', (tester) async {
    await tester.pumpWidget(
      _wrap(const SourcedValue('Giới hạn lưới 500 kW', 'CONFIG')),
    );
    expect(find.text('Cấu hình'), findsOneWidget);
  });
}
