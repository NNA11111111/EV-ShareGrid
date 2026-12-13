import 'package:geolocator/geolocator.dart';
import 'package:latlong2/latlong.dart';

class LocationUnavailable implements Exception {
  const LocationUnavailable(this.message);

  final String message;

  @override
  String toString() => message;
}

Future<LatLng> Function() locateUser = _deviceLocation;

Future<LatLng> _deviceLocation() async {
  if (!await Geolocator.isLocationServiceEnabled()) {
    throw const LocationUnavailable(
      'Định vị trên máy đang tắt. Hãy bật định vị rồi thử lại.',
    );
  }
  var permission = await Geolocator.checkPermission();
  if (permission == LocationPermission.denied) {
    permission = await Geolocator.requestPermission();
  }
  switch (permission) {
    case LocationPermission.denied:
      throw const LocationUnavailable('Bạn chưa cấp quyền vị trí cho app.');
    case LocationPermission.deniedForever:
      throw const LocationUnavailable(
        'Quyền vị trí đang bị chặn. Hãy mở lại trong Cài đặt của máy.',
      );
    case LocationPermission.whileInUse ||
        LocationPermission.always ||
        LocationPermission.unableToDetermine:
      break;
  }
  try {
    final position = await Geolocator.getCurrentPosition(
      locationSettings: const LocationSettings(
        accuracy: LocationAccuracy.high,
        timeLimit: Duration(seconds: 15),
      ),
    );
    return LatLng(position.latitude, position.longitude);
  } catch (_) {
    throw const LocationUnavailable(
      'Không lấy được vị trí hiện tại. Hãy thử lại.',
    );
  }
}
