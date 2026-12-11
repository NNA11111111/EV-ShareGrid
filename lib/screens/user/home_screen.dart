import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../data/notification_feed.dart';
import '../../theme.dart';
import '../../widgets/api_content.dart';
import '../../widgets/charts.dart';
import '../../widgets/common.dart';
import '../../widgets/glass.dart';

class HomeScreen extends StatefulWidget {
  const HomeScreen({super.key, this.client});

  final ApiClient? client;

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> {
  ApiClient get _api => widget.client ?? apiClient;
  late var _stations = _api.getStations();
  late final _tariffs = _api.getTariffs();
  late var _requests = _api.role == 'USER'
      ? _api.getMyRequests(limit: 1)
      : null;
  // Unread badge on the bell, live while Home is visible.
  late final _inbox = NotificationFeed(_api)..start();
  late final _lifecycle = AppLifecycleListener(
    onHide: _inbox.stop,
    onShow: _inbox.start,
  );

  @override
  void initState() {
    super.initState();
    _lifecycle;
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    _inbox.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final fullName = _api.currentUser?['full_name']?.toString();
    final vehicles = (_api.currentUser?['vehicles'] as List?)?.whereType<Map>();
    final vehicle = vehicles?.firstOrNull;
    return UserScaffold(
      tab: UserTab.home,
      showSimulationTag: false,
      children: [
        Row(
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const MutedText('Đà Nẵng'),
                  Text(
                    fullName == null ? 'Chào bạn' : 'Chào $fullName',
                    style: AppFonts.display(size: 26),
                  ),
                ],
              ),
            ),
            ListenableBuilder(
              listenable: _inbox,
              builder: (context, _) {
                final unread = _inbox.unreadCount;
                return CircleIconButton(
                  AppIcons.bell,
                  badge: unread > 0,
                  tooltip: unread > 0
                      ? 'Thông báo ($unread chưa đọc)'
                      : 'Thông báo',
                  onTap: () => context.go('/notifications'),
                );
              },
            ),
          ],
        ),
        if (vehicle != null)
          AppCard(
            color: AppColors.sky200,
            onTap: () => context.go('/garage'),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                BoldText(
                  '${vehicle['nickname'] ?? vehicle['model_name']} · ${vehicle['plate_number'] ?? '—'}',
                  color: AppColors.skyInk,
                ),
                const Gap(4),
                MutedText(
                  '${vehicle['brand']} ${vehicle['model_name']} · ${vehicle['connector_type']}',
                  color: AppColors.skyInk,
                ),
              ],
            ),
          ),
        FutureBuilder<List<Map<String, dynamic>>>(
          future: _tariffs,
          builder: (context, snapshot) {
            final tariffs = snapshot.data;
            final nowHour = vietnamWallTime(DateTime.now()).hour;
            return AppCard(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      const Expanded(
                        child: BoldText('Khung giờ biểu giá', size: 16),
                      ),
                      Container(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 8,
                          vertical: 3,
                        ),
                        decoration: BoxDecoration(
                          color: AppColors.sky100,
                          borderRadius: BorderRadius.circular(6),
                        ),
                        child: Row(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Container(
                              width: 6,
                              height: 6,
                              decoration: const BoxDecoration(
                                color: AppColors.blue,
                                shape: BoxShape.circle,
                              ),
                            ),
                            const Gap(4),
                            Text(
                              'Hiện tại: ${nowHour}h',
                              style: AppFonts.body(
                                size: 11,
                                weight: FontWeight.w600,
                                color: AppColors.skyInk,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                  const Gap(10),
                  TariffStrip(highlightHour: nowHour, tariffs: tariffs),
                  const Gap(10),
                  if (snapshot.hasError)
                    const MutedText(
                      'Chưa tải được biểu giá từ máy chủ.',
                      size: 12,
                    )
                  else if (tariffs != null)
                    Wrap(
                      spacing: 16,
                      runSpacing: 6,
                      children: [
                        for (final (tier, color, label) in const [
                          ('OFF_PEAK', AppColors.offPeak, 'Thấp điểm'),
                          ('NORMAL', AppColors.normal, 'Bình thường'),
                          ('PEAK', AppColors.peak, 'Cao điểm'),
                        ])
                          if (_tierPrice(tariffs, tier) case final price?)
                            _TariffLegend(
                              color: color,
                              label: label,
                              price: price,
                            ),
                      ],
                    ),
                ],
              ),
            );
          },
        ),
        Row(
          children: [
            for (final (icon, label, route) in const [
              (AppIcons.map, 'Bản đồ', '/map'),
              (AppIcons.calendar, 'Đặt lịch', '/booking'),
              (AppIcons.ai, 'Lịch', '/schedule'),
              (AppIcons.car, 'Xe của tôi', '/garage'),
            ])
              Expanded(
                child: InkWell(
                  borderRadius: BorderRadius.circular(18),
                  onTap: () => context.go(route),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(vertical: 4),
                    child: Column(
                      children: [
                        IconBox(
                          icon,
                          size: 52,
                          iconSize: 24,
                          bg: AppColors.sky200,
                          fg: AppColors.skyInk,
                        ),
                        const Gap(6),
                        Text(
                          label,
                          style: AppFonts.body(
                            size: 12,
                            weight: FontWeight.w600,
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
          ],
        ),
        SectionHeader(
          'Trạm đang hoạt động',
          action: 'Xem bản đồ',
          onAction: () => context.go('/map'),
        ),
        FutureBuilder<List<Map<String, dynamic>>>(
          future: _stations,
          builder: (context, snapshot) {
            if (snapshot.connectionState == ConnectionState.waiting) {
              return const LinearProgressIndicator();
            }
            if (snapshot.hasError) {
              return ApiErrorCard(
                error: snapshot.error!,
                onRetry: () => setState(() => _stations = _api.getStations()),
              );
            }
            final stations = (snapshot.data ?? const [])
                .where((station) => station['status'] == 'ACTIVE')
                .take(3)
                .toList();
            if (stations.isEmpty) {
              return const AppCard(
                child: MutedText('Chưa có trạm đang hoạt động.'),
              );
            }
            return Column(
              children: [
                for (final station in stations)
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: const IconBox(AppIcons.station, size: 40),
                    title: BoldText(station['name']?.toString() ?? 'Trạm sạc'),
                    subtitle: MutedText(station['address']?.toString() ?? '—'),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () =>
                        context.go('/station/${station['station_id']}'),
                  ),
              ],
            );
          },
        ),
        SectionHeader(
          'Lịch gần nhất',
          action: 'Lịch đặt',
          onAction: () => context.go('/sessions'),
        ),
        if (_requests == null)
          const SignInCard('Đăng nhập bằng tài khoản User để xem lịch sạc.')
        else
          FutureBuilder<List<Map<String, dynamic>>>(
            future: _requests,
            builder: (context, snapshot) {
              if (snapshot.connectionState == ConnectionState.waiting) {
                return const LinearProgressIndicator();
              }
              if (snapshot.hasError) {
                return ApiErrorCard(
                  error: snapshot.error!,
                  onRetry: () =>
                      setState(() => _requests = _api.getMyRequests(limit: 1)),
                );
              }
              final latest = snapshot.data?.firstOrNull;
              if (latest == null) {
                return const AppCard(child: MutedText('Chưa có lịch sạc.'));
              }
              return AppCard(
                onTap: () =>
                    context.go('/schedule?requestId=${latest['request_id']}'),
                child: Row(
                  children: [
                    Expanded(
                      child: BoldText(
                        'Yêu cầu #${latest['request_id']} · ${latest['station_name'] ?? 'Trạm sạc'}',
                      ),
                    ),
                    Pill(latest['status']?.toString() ?? '—'),
                  ],
                ),
              );
            },
          ),
      ],
    );
  }
}

/// Price label for one tier of `GET /tariffs`, or null when the tier is absent.
String? _tierPrice(List<Map<String, dynamic>> rows, String tier) {
  final prices = {
    for (final row in rows)
      if (row['tariff_tier']?.toString().toUpperCase() == tier)
        if (row['vnd_per_kwh'] case final num price) price.round(),
  }.toList()..sort();
  if (prices.isEmpty) return null;
  final range = prices.length == 1
      ? vnInt(prices.first)
      : '${vnInt(prices.first)}–${vnInt(prices.last)}';
  return '$range đ/kWh';
}

class _TariffLegend extends StatelessWidget {
  const _TariffLegend({
    required this.color,
    required this.label,
    required this.price,
  });

  final Color color;
  final String label;
  final String price;

  @override
  Widget build(BuildContext context) => Row(
    mainAxisSize: MainAxisSize.min,
    children: [
      Container(
        width: 10,
        height: 10,
        decoration: BoxDecoration(
          color: color,
          borderRadius: BorderRadius.circular(2),
        ),
      ),
      const Gap(5),
      Text(
        '$label: $price',
        style: AppFonts.body(size: 11, color: AppColors.body),
      ),
    ],
  );
}
