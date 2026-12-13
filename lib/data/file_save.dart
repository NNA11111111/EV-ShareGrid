import 'file_save_stub.dart'
    if (dart.library.js_interop) 'file_save_web.dart'
    as impl;

/// Saves [content] as [filename]: a browser download on the web; elsewhere
/// (no file picker dependency) the text is copied to the clipboard.
///
/// Returns true when a download was started, false when it was copied.
Future<bool> saveTextFile(
  String filename,
  String content, {
  String mimeType = 'text/csv;charset=utf-8',
}) => impl.saveTextFile(filename, content, mimeType: mimeType);
