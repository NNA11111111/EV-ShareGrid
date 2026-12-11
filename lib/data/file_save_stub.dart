import 'package:flutter/services.dart';

Future<bool> saveTextFile(
  String filename,
  String content, {
  required String mimeType,
}) async {
  await Clipboard.setData(ClipboardData(text: content));
  return false;
}
