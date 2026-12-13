import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

void main() {
  test('Dockerfile.web dùng đúng phiên bản Flutter của CI', () {
    final docker = File('Dockerfile.web').readAsStringSync();
    final dockerVersion = RegExp(
      r'ARG FLUTTER_VERSION=(\S+)',
    ).firstMatch(docker)?.group(1);
    final ciVersions = {
      for (final file in Directory(
        '.github/workflows',
      ).listSync().whereType<File>())
        if (file.path.endsWith('.yml') || file.path.endsWith('.yaml'))
          ...RegExp(
            r"flutter-version:\s*'?([0-9.]+)'?",
          ).allMatches(file.readAsStringSync()).map((m) => m.group(1)),
    };
    expect(dockerVersion, isNotNull);
    expect(ciVersions, isNotEmpty);
    expect(ciVersions, {dockerVersion});
  });

  test('Dockerfile.web kiểm SHA-256 bản Flutter tải về', () {
    final docker = File('Dockerfile.web').readAsStringSync();
    expect(RegExp(r'ARG FLUTTER_SHA256=[0-9a-f]{64}').hasMatch(docker), isTrue);
    expect(docker, contains('sha256sum -c'));
  });
}
