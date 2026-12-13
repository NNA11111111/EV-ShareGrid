import 'package:ev_sharegrid/theme.dart';
import 'package:ev_sharegrid/widgets/common.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  group('formatVnd', () {
    test('làm tròn tới đồng, nhóm nghìn bằng dấu chấm', () {
      expect(formatVnd(1234567.6), '1.234.568 đ');
      expect(formatVnd(0), '0 đ');
      expect(formatVnd(-1500), '-1.500 đ');
      expect(formatVnd(-0.4), '0 đ');
    });

    test('không có giá trị thì hiện gạch ngang', () {
      expect(formatVnd(null), '—');
    });
  });

  group(
    'solverStatusPill dùng chung cho màn kết quả lịch và giám sát ADMIN',
    () {
      Pill pill(String status) => solverStatusPill(status) as Pill;

      test('FEASIBLE cùng một màu Sky 200 ở mọi màn', () {
        expect(pill('FEASIBLE').bg, AppColors.sky200);
        expect(pill('FEASIBLE').fg, AppColors.skyInk);
      });

      test('OPTIMAL/COMPLETED xanh lá, FALLBACK/SUPERSEDED cam, lỗi đỏ', () {
        expect(pill('OPTIMAL').bg, AppColors.successBg);
        expect(pill('COMPLETED').bg, AppColors.successBg);
        expect(pill('FALLBACK').bg, AppColors.warningBg);
        expect(pill('FALLBACK').icon, Icons.warning_amber_rounded);
        expect(pill('SUPERSEDED').bg, AppColors.warningBg);
        for (final status in ['ERROR', 'INFEASIBLE', 'FAILED']) {
          expect(pill(status).bg, AppColors.redBg, reason: status);
        }
      });

      test('trạng thái chờ không phải lỗi', () {
        expect(pill('QUEUED').bg, AppColors.bg);
        expect(pill('RUNNING').bg, AppColors.sky200);
      });
    },
  );
}
