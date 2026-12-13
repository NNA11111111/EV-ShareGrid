import 'package:flutter/material.dart';
import 'package:flutter_map/flutter_map.dart';
import 'package:go_router/go_router.dart';
import 'package:latlong2/latlong.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../data/location.dart';
import '../../theme.dart';
import '../../widgets/api_content.dart';
import '../../widgets/common.dart';
import '../../widgets/glass.dart';

class MapScreen extends StatefulWidget {
  const MapScreen({super.key, this.client});

  final ApiClient? client;

  @override
  State<MapScreen> createState() => _MapScreenState();
}

/// Whether [station] (`is_24h`, `open_time`, `close_time` as "HH:MM" or
/// "HH:MM:SS") is open at [instant], in Vietnam time. A window whose close
/// is not after its open runs past midnight. Unknown hours count as open.
bool stationOpenAt(Map<String, dynamic> station, DateTime instant) {
  if (station['is_24h'] == true) return true;
  int? minutes(Object? value) {
    final parts = value?.toString().split(':') ?? const [];
    if (parts.length < 2) return null;
    final hour = int.tryParse(parts[0]);
    final minute = int.tryParse(parts[1]);
    return hour == null || minute == null ? null : hour * 60 + minute;
  }

  final open = minutes(station['open_time']);
  final close = minutes(station['close_time']);
  if (open == null || close == null) return true;
  final wall = vietnamWallTime(instant);
  final now = wall.hour * 60 + wall.minute;
  return open < close ? now >= open && now < close : now >= open || now < close;
}

class _MapScreenState extends State<MapScreen> {
  static const _daNang = LatLng(16.0544, 108.2022);
  static const _radiiKm = [2, 5, 10, 25];
  static const _connectors = ['CCS2', 'Type2', 'CHAdeMO', 'AC_HOME'];

  ApiClient get _api => widget.client ?? apiClient;
  late var _stations = _load();
  bool _activeOnly = true;
  bool _openNow = false;
  String? _vehicleType;
  String? _connector;
  int? _radiusKm;
  bool _filtersExpanded = false;
  LatLng? _userLocation;
  bool _locating = false;
  String? _locationError;
  String _query = '';
  Map<String, dynamic>? _selectedStation;

  /// Filters go to the server (so `free_ports` counts only the chosen
  /// connector) and are re-applied in [_matches] on the returned rows.
  LatLng get _origin => _userLocation ?? _daNang;

  Future<List<Map<String, dynamic>>> _load() => _api.getStations(
    lat: _radiusKm == null ? null : _origin.latitude,
    lng: _radiusKm == null ? null : _origin.longitude,
    radiusKm: (_radiusKm ?? 25).toDouble(),
    connectorType: _connector,
    vehicleType: _vehicleType,
  );

  void _reload(VoidCallback change) => setState(() {
    change();
    _selectedStation = null;
    _stations = _load();
  });

  Future<void> _locate() async {
    setState(() {
      _locating = true;
      _locationError = null;
    });
    try {
      final here = await locateUser();
      if (!mounted) return;
      _reload(() => _userLocation = here);
    } on LocationUnavailable catch (error) {
      if (mounted) setState(() => _locationError = error.message);
    } finally {
      if (mounted) setState(() => _locating = false);
    }
  }

  bool _located(Map<String, dynamic> station) {
    final lat = station['lat'];
    final lng = station['lng'];
    return lat is num && lng is num && lat.abs() <= 90 && lng.abs() <= 180;
  }

  bool _matches(Map<String, dynamic> station, DateTime now) {
    final connectors = station['connector_types'];
    final vehicleType = station['supported_vehicle_type']?.toString() ?? 'ALL';
    final distance = station['distance_km'];
    return _located(station) &&
        (!_activeOnly || station['status'] == 'ACTIVE') &&
        (_vehicleType == null ||
            vehicleType == 'ALL' ||
            vehicleType == _vehicleType) &&
        (_connector == null ||
            connectors is! List ||
            connectors.contains(_connector)) &&
        (_radiusKm == null || (distance is num && distance <= _radiusKm!)) &&
        (!_openNow || stationOpenAt(station, now)) &&
        '${station['name']} ${station['address']}'.toLowerCase().contains(
          _query,
        );
  }

  Widget _choice(
    String key,
    String label, {
    required bool selected,
    required VoidCallback onTap,
  }) => FilterChip(
    key: ValueKey(key),
    label: Text(label),
    selected: selected,
    showCheckmark: false,
    onSelected: (_) => onTap(),
  );

  Widget _chipRow(List<Widget> chips) =>
      Wrap(spacing: 6, runSpacing: 6, children: chips);

  static const _vehicleLabels = {
    null: 'Mọi loại xe',
    'CAR': 'Ô tô',
    'MOTORBIKE': 'Xe máy',
  };

  static String _distanceLabel(int? radius) =>
      radius == null ? 'Mọi khoảng cách' : '≤ $radius km';

  Widget _filterToggle() {
    final hidden = [_openNow, _activeOnly].where((on) => on).length;
    return TextButton(
      key: const ValueKey('filter-toggle'),
      onPressed: () => setState(() => _filtersExpanded = !_filtersExpanded),
      child: Text(
        _filtersExpanded
            ? 'Thu gọn'
            : hidden > 0
            ? 'Xem thêm ($hidden)'
            : 'Xem thêm',
      ),
    );
  }

  Widget _filters() => _filtersExpanded ? _allFilters() : _collapsedFilters();

  Widget _collapsedFilters() => _chipRow([
    for (final (key, label) in [
      ('vehicle', _vehicleLabels[_vehicleType]!),
      ('connector', _connector ?? 'Mọi đầu nối'),
      ('distance', _distanceLabel(_radiusKm)),
    ])
      _choice(
        'filter-summary-$key',
        label,
        selected: true,
        onTap: () => setState(() => _filtersExpanded = true),
      ),
    _filterToggle(),
  ]);

  Widget _allFilters() => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      _chipRow([
        for (final MapEntry(key: type, value: label) in _vehicleLabels.entries)
          _choice(
            'filter-vehicle-${type ?? 'ALL'}',
            label,
            selected: _vehicleType == type,
            onTap: () => _reload(() => _vehicleType = type),
          ),
      ]),
      const Gap(6),
      _chipRow([
        for (final connector in [null, ..._connectors])
          _choice(
            'filter-connector-${connector ?? 'ALL'}',
            connector ?? 'Mọi đầu nối',
            selected: _connector == connector,
            onTap: () => _reload(() => _connector = connector),
          ),
      ]),
      const Gap(6),
      _chipRow([
        for (final radius in [null, ..._radiiKm])
          _choice(
            'filter-distance-${radius ?? 'ALL'}',
            _distanceLabel(radius),
            selected: _radiusKm == radius,
            onTap: () => _reload(() => _radiusKm = radius),
          ),
      ]),
      const Gap(6),
      _chipRow([
        FilterChip(
          key: const ValueKey('filter-open-now'),
          label: const Text('Đang mở cửa'),
          selected: _openNow,
          onSelected: (value) => setState(() => _openNow = value),
        ),
        FilterChip(
          key: const ValueKey('filter-active'),
          label: const Text('Đang hoạt động'),
          selected: _activeOnly,
          onSelected: (value) => setState(() => _activeOnly = value),
        ),
        _filterToggle(),
      ]),
    ],
  );

  /// "2/4 cổng trống · 2.700 đ/kWh · phí dịch vụ 10.000 đ"; parts the server
  /// did not send are left out.
  static String _summary(Map<String, dynamic> station) {
    final free = station['free_ports'];
    final total = station['port_count'];
    final price = station['current_price_vnd'];
    final fee = station['service_fee_vnd'];
    final distance = station['distance_km'];
    return [
      if (free is num && total is num) '$free/$total cổng trống',
      if (price is num) '${vnInt(price)} đ/kWh',
      if (fee is num) 'phí dịch vụ ${vnInt(fee)} đ',
      if (distance is num) '${vnDec(distance, 1)} km',
    ].join(' · ');
  }

  @override
  Widget build(BuildContext context) => UserScaffold(
    tab: UserTab.map,
    showSimulationTag: false,
    children: [
      const MobileHeader(title: 'Bản đồ trạm sạc'),
      TextField(
        decoration: const InputDecoration(
          labelText: 'Tìm trạm theo tên hoặc địa chỉ',
          prefixIcon: Icon(Icons.search),
        ),
        onChanged: (value) =>
            setState(() => _query = value.trim().toLowerCase()),
      ),
      _filters(),
      if (_radiusKm != null)
        MutedText(
          _userLocation == null
              ? 'Khoảng cách tính từ trung tâm Đà Nẵng (chưa định vị).'
              : 'Khoảng cách tính từ vị trí của bạn.',
          size: 12,
        ),
      if (_locationError != null)
        MutedText(_locationError!, size: 12, color: AppColors.red),
      FutureBuilder<List<Map<String, dynamic>>>(
        future: _stations,
        builder: (context, snapshot) {
          if (snapshot.connectionState == ConnectionState.waiting) {
            return const LinearProgressIndicator();
          }
          if (snapshot.hasError) {
            return ApiErrorCard(
              error: snapshot.error!,
              onRetry: () => _reload(() {}),
            );
          }
          final now = DateTime.now();
          final stations = (snapshot.data ?? const [])
              .where((station) => _matches(station, now))
              .toList();
          if (stations.isEmpty) {
            return const AppCard(
              child: MutedText('Không tìm thấy trạm phù hợp bộ lọc.'),
            );
          }
          return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              OsmStationMap(
                stations: stations,
                userLocation: _userLocation,
                locating: _locating,
                onLocate: _locate,
                selectedStation: _selectedStation,
                onSelectStation: (station) {
                  setState(() => _selectedStation = station);
                },
              ),
              if (_selectedStation != null) ...[
                const Gap(8),
                AppCard(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Expanded(
                            child: BoldText(
                              _selectedStation!['name']?.toString() ??
                                  'Trạm sạc',
                              size: 15,
                              maxLines: 1,
                            ),
                          ),
                          IconButton(
                            icon: const Icon(Icons.close, size: 18),
                            onPressed: () =>
                                setState(() => _selectedStation = null),
                            visualDensity: VisualDensity.compact,
                            padding: EdgeInsets.zero,
                          ),
                        ],
                      ),
                      const Gap(4),
                      MutedText(
                        _selectedStation!['address']?.toString() ?? '—',
                        size: 12,
                      ),
                      const Gap(8),
                      Row(
                        children: [
                          Expanded(
                            child: Wrap(
                              spacing: 8,
                              runSpacing: 4,
                              crossAxisAlignment: WrapCrossAlignment.center,
                              children: [
                                _selectedStation!['status'] == 'ACTIVE'
                                    ? Pill.success('Đang hoạt động')
                                    : const Pill('Chưa mở'),
                                if (_selectedStation!['distance_km'] is num)
                                  MutedText(
                                    'Cách ${vnDec((_selectedStation!['distance_km'] as num).toDouble(), 1)} km',
                                    size: 12,
                                  ),
                              ],
                            ),
                          ),
                          const Gap(8),
                          AppButton(
                            label: 'Xem chi tiết',
                            radius: 999,
                            fontSize: 12,
                            height: 40,
                            expand: false,
                            onPressed: () => context.go(
                              '/station/${_selectedStation!['station_id']}',
                            ),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
              ],
              const Gap(8),
              MutedText(
                '${stations.length} trạm trên bản đồ · bấm vào điểm để xem nhanh',
                size: 12,
              ),
              for (final station in stations)
                ListTile(
                  contentPadding: EdgeInsets.zero,
                  leading: const IconBox(AppIcons.station, size: 36),
                  title: BoldText(station['name']?.toString() ?? 'Trạm sạc'),
                  subtitle: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      MutedText(station['address']?.toString() ?? '—'),
                      if (_summary(station) case final line
                          when line.isNotEmpty)
                        MutedText(line, size: 12),
                    ],
                  ),
                  trailing: station['status'] == 'ACTIVE'
                      ? Pill.success('Hoạt động')
                      : const Pill('Chưa mở'),
                  onTap: () {
                    setState(() => _selectedStation = station);
                    context.go('/station/${station['station_id']}');
                  },
                ),
            ],
          );
        },
      ),
    ],
  );
}

class OsmStationMap extends StatelessWidget {
  const OsmStationMap({
    super.key,
    required this.stations,
    required this.selectedStation,
    required this.onSelectStation,
    this.userLocation,
    this.locating = false,
    this.onLocate,
  });

  final List<Map<String, dynamic>> stations;
  final Map<String, dynamic>? selectedStation;
  final ValueChanged<Map<String, dynamic>> onSelectStation;
  final LatLng? userLocation;
  final bool locating;
  final VoidCallback? onLocate;

  @override
  Widget build(BuildContext context) {
    return ClipRRect(
      borderRadius: BorderRadius.circular(16),
      child: Container(
        height: 280,
        decoration: BoxDecoration(
          color: AppColors.sky200,
          borderRadius: BorderRadius.circular(16),
          border: Border.all(color: AppColors.border),
        ),
        child: Stack(
          children: [
            FlutterMap(
              key: ValueKey(userLocation),
              options: MapOptions(
                initialCenter: userLocation ?? const LatLng(16.0544, 108.2022),
                initialZoom: userLocation == null ? 12.5 : 14,
                minZoom: 9.0,
                maxZoom: 18.0,
              ),
              children: [
                TileLayer(
                  urlTemplate: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
                  userAgentPackageName: 'vn.sharegrid.ev_sharegrid',
                ),
                MarkerLayer(
                  markers: [
                    for (final station in stations)
                      Marker(
                        point: LatLng(
                          (station['lat'] as num).toDouble(),
                          (station['lng'] as num).toDouble(),
                        ),
                        width: 36,
                        height: 36,
                        child: GestureDetector(
                          key: ValueKey('station-pin-${station['station_id']}'),
                          onTap: () => onSelectStation(station),
                          child: _MapPin(
                            active: station['status'] == 'ACTIVE',
                            selected:
                                selectedStation?['station_id'] ==
                                station['station_id'],
                          ),
                        ),
                      ),
                    if (userLocation case final here?)
                      Marker(
                        key: const ValueKey('user-location-marker'),
                        point: here,
                        width: 22,
                        height: 22,
                        child: const _UserDot(),
                      ),
                  ],
                ),
              ],
            ),
            if (onLocate != null)
              Positioned(
                right: 10,
                bottom: 10,
                child: locating
                    ? const SizedBox(
                        width: 44,
                        height: 44,
                        child: Material(
                          color: Colors.white,
                          shape: CircleBorder(),
                          child: Padding(
                            padding: EdgeInsets.all(12),
                            child: CircularProgressIndicator(strokeWidth: 2),
                          ),
                        ),
                      )
                    : CircleIconButton(
                        Icons.my_location_rounded,
                        key: const ValueKey('locate-me'),
                        tooltip: 'Vị trí của tôi',
                        onTap: onLocate,
                      ),
              ),
            Positioned(
              top: 8,
              left: 10,
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                decoration: BoxDecoration(
                  color: Colors.white.withValues(alpha: 0.9),
                  borderRadius: BorderRadius.circular(6),
                  boxShadow: const [
                    BoxShadow(
                      color: Colors.black12,
                      blurRadius: 4,
                      offset: Offset(0, 2),
                    ),
                  ],
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Container(
                      width: 8,
                      height: 8,
                      decoration: const BoxDecoration(
                        color: AppColors.blue,
                        shape: BoxShape.circle,
                      ),
                    ),
                    const Gap(4),
                    Text(
                      'Bản đồ OpenStreetMap',
                      style: AppFonts.body(size: 11, weight: FontWeight.w600),
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _MapPin extends StatelessWidget {
  const _MapPin({required this.active, required this.selected});

  final bool active;
  final bool selected;

  @override
  Widget build(BuildContext context) {
    final bgColor = active ? AppColors.blue : const Color(0xFF8E99A8);
    final size = selected ? 36.0 : 28.0;

    return Center(
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 200),
        width: size,
        height: size,
        decoration: BoxDecoration(
          color: bgColor,
          shape: BoxShape.circle,
          border: Border.all(
            color: selected ? AppColors.navy : Colors.white,
            width: selected ? 3.0 : 2.0,
          ),
          boxShadow: [
            BoxShadow(
              color: Colors.black.withValues(alpha: 0.25),
              blurRadius: 4,
              offset: const Offset(0, 2),
            ),
          ],
        ),
        child: Icon(
          Icons.ev_station_rounded,
          color: Colors.white,
          size: selected ? 20.0 : 15.0,
        ),
      ),
    );
  }
}

class _UserDot extends StatelessWidget {
  const _UserDot();

  @override
  Widget build(BuildContext context) => Container(
    decoration: BoxDecoration(
      color: AppColors.blue,
      shape: BoxShape.circle,
      border: Border.all(color: Colors.white, width: 3),
      boxShadow: [
        BoxShadow(
          color: AppColors.blue.withValues(alpha: 0.35),
          blurRadius: 8,
          spreadRadius: 4,
        ),
      ],
    ),
  );
}
