import 'package:ev_sharegrid/theme.dart';
import 'package:ev_sharegrid/widgets/glass.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  setUpAll(() => AppFonts.enabled = false);

  Future<void> pumpNav(WidgetTester tester, UserTab current) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = const Size(360, 640);
    addTearDown(tester.view.reset);
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: Center(child: GlassNavBar(current: current)),
        ),
      ),
    );
    await tester.pumpAndSettle();
  }

  BoxDecoration bubble(WidgetTester tester, UserTab tab) {
    final box = tester.widget<Container>(
      find
          .descendant(
            of: find.byKey(ValueKey('nav-bubble-${tab.name}')),
            matching: find.byType(Container),
          )
          .first,
    );
    return box.decoration! as BoxDecoration;
  }

  testWidgets('tab đang chọn là giọt kính: gần cao bằng thanh, viền sáng, '
      'quầng sáng tỏa từ giữa', (tester) async {
    await pumpNav(tester, UserTab.map);

    final on = bubble(tester, UserTab.map);
    expect(on.gradient, isA<RadialGradient>());
    expect(on.border, isNotNull);
    expect((on.border! as Border).top.color.a, greaterThan(.9));
    expect(on.boxShadow, isNotEmpty);
    expect(on.boxShadow!.first.color.a, greaterThan(0));

    final bubbleHeight = tester
        .getSize(find.byKey(const ValueKey('nav-bubble-map')))
        .height;
    final barHeight = tester.getSize(find.byType(GlassNavBar)).height;
    expect(bubbleHeight, greaterThan(barHeight * .7));
  });

  testWidgets('tab không chọn không có giọt kính', (tester) async {
    await pumpNav(tester, UserTab.map);

    for (final tab in UserTab.values.where((tab) => tab != UserTab.map)) {
      final off = bubble(tester, tab);
      expect(off.gradient, isNull, reason: tab.name);
      expect(off.boxShadow!.every((s) => s.color.a == 0), isTrue);
    }
  });
}
