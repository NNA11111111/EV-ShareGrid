import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:google_fonts/google_fonts.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('font thiết kế nạp từ assets, không cần tải từ mạng', () async {
    GoogleFonts.config.allowRuntimeFetching = false;
    for (final weight in [
      FontWeight.w400,
      FontWeight.w500,
      FontWeight.w600,
      FontWeight.w700,
    ]) {
      GoogleFonts.bricolageGrotesque(fontWeight: weight);
      GoogleFonts.plusJakartaSans(fontWeight: weight);
    }
    await expectLater(GoogleFonts.pendingFonts(), completes);
  });
}
