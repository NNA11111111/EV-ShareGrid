import 'package:flutter/material.dart';
import 'package:flutter_map/flutter_map.dart';
import 'package:latlong2/latlong.dart';

import '../theme.dart';
import 'common.dart';

class LocationPickerDialog extends StatefulWidget {
  const LocationPickerDialog({super.key, this.initial});

  final LatLng? initial;

  static Future<LatLng?> show(BuildContext context, {LatLng? initial}) =>
      showDialog<LatLng>(
        context: context,
        builder: (context) => LocationPickerDialog(initial: initial),
      );

  @override
  State<LocationPickerDialog> createState() => _LocationPickerDialogState();
}

class _LocationPickerDialogState extends State<LocationPickerDialog> {
  late LatLng? _picked = widget.initial;

  static String _coord(double value) => value.toStringAsFixed(6);

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('Chọn vị trí trạm'),
    content: SizedBox(
      width: 480,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const MutedText('Chạm vào bản đồ để đặt vị trí trạm.'),
          const Gap(8),
          ClipRRect(
            borderRadius: BorderRadius.circular(12),
            child: SizedBox(
              height: 320,
              child: FlutterMap(
                key: const ValueKey('location-picker-map'),
                options: MapOptions(
                  initialCenter:
                      widget.initial ?? const LatLng(16.0544, 108.2022),
                  initialZoom: widget.initial == null ? 12.5 : 15,
                  minZoom: 5,
                  maxZoom: 18,
                  onTap: (_, point) => setState(() => _picked = point),
                ),
                children: [
                  TileLayer(
                    urlTemplate:
                        'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
                    userAgentPackageName: 'vn.sharegrid.ev_sharegrid',
                  ),
                  if (_picked case final point?)
                    MarkerLayer(
                      markers: [
                        Marker(
                          point: point,
                          width: 36,
                          height: 36,
                          child: const Icon(
                            Icons.location_on,
                            color: AppColors.red,
                            size: 36,
                          ),
                        ),
                      ],
                    ),
                ],
              ),
            ),
          ),
          const Gap(8),
          MutedText(
            _picked == null
                ? 'Chưa chọn vị trí.'
                : 'Vĩ độ ${_coord(_picked!.latitude)} · '
                      'Kinh độ ${_coord(_picked!.longitude)}',
            key: const ValueKey('location-picker-value'),
          ),
        ],
      ),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('Hủy'),
      ),
      FilledButton(
        onPressed: _picked == null
            ? null
            : () => Navigator.pop(context, _picked),
        child: const Text('Dùng vị trí này'),
      ),
    ],
  );
}
