import 'dart:math';

String newIdempotencyKey(String prefix, {Random? random}) {
  final source = random ?? Random.secure();
  final hex = StringBuffer();
  for (var i = 0; i < 16; i++) {
    hex.write(source.nextInt(256).toRadixString(16).padLeft(2, '0'));
  }
  return '$prefix-$hex';
}
