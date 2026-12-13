import 'dart:js_interop';

@JS('Blob')
extension type _Blob._(JSObject _) implements JSObject {
  external factory _Blob(JSArray<JSString> parts, _BlobOptions options);
}

extension type _BlobOptions._(JSObject _) implements JSObject {
  external factory _BlobOptions({String type});
}

@JS('URL')
extension type _Url._(JSObject _) implements JSObject {
  external static String createObjectURL(_Blob blob);
  external static void revokeObjectURL(String url);
}

extension type _Document._(JSObject _) implements JSObject {
  external _Anchor createElement(String tag);
}

extension type _Anchor._(JSObject _) implements JSObject {
  external set href(String value);
  external set download(String value);
  external void click();
}

@JS('document')
external _Document get _document;

/// Downloads through a Blob URL, so the authenticated response fetched by
/// `ApiClient` is saved without a second, header-less request.
Future<bool> saveTextFile(
  String filename,
  String content, {
  required String mimeType,
}) async {
  final blob = _Blob([content.toJS].toJS, _BlobOptions(type: mimeType));
  final url = _Url.createObjectURL(blob);
  final anchor = _document.createElement('a')
    ..href = url
    ..download = filename;
  anchor.click();
  _Url.revokeObjectURL(url);
  return true;
}
