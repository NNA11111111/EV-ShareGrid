import 'dart:convert';

import 'package:flutter/material.dart';

import '../../data/api.dart';
import '../../data/charging_time.dart';
import '../../widgets/api_content.dart';
import '../../widgets/common.dart';
import '../../widgets/web_shell.dart';
import 'admin_common.dart';

/// A6 – Audit log: who changed which cluster/station/port, when, old → new
/// (`GET /admin/audit-logs`), with filters and paging.
class AdminAuditScreen extends StatefulWidget {
  const AdminAuditScreen({super.key, this.client});
  final ApiClient? client;

  @override
  State<AdminAuditScreen> createState() => _AdminAuditScreenState();
}

const _actions = {
  'CLUSTER_CREATED': 'Tạo cụm',
  'CLUSTER_UPDATED': 'Sửa cụm',
  'TARIFFS_REPLACED': 'Thay biểu giá',
  'STATION_CREATED': 'Đăng ký trạm',
  'STATION_UPDATED': 'Sửa trạm',
  'STATION_STATUS_CHANGED': 'Đổi trạng thái trạm',
  'STATION_VERIFIED': 'Duyệt trạm',
  'STATION_UNVERIFIED': 'Gỡ duyệt trạm',
  'STATION_REJECTED': 'Từ chối trạm',
  'STATION_LOCKED': 'Khóa trạm',
  'PORT_CREATED': 'Thêm cổng',
  'PORT_STATUS_CHANGED': 'Đổi trạng thái cổng',
};

const _entities = {
  'grid_cluster': 'Cụm điều phối',
  'charging_station': 'Trạm sạc',
  'port': 'Cổng sạc',
};

class _AdminAuditScreenState extends State<AdminAuditScreen> {
  static const _pageSize = 50;

  ApiClient get _api => widget.client ?? apiClient;
  final _entityId = TextEditingController();
  String? _role;
  String? _entityType;
  String? _action;
  int _offset = 0;
  late Future<Map<String, dynamic>> _page = _load();

  @override
  void dispose() {
    _entityId.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _load() => _api.getAuditLogs(
    limit: _pageSize,
    offset: _offset,
    filters: {
      'actor_role': ?_role,
      'entity_type': ?_entityType,
      'action': ?_action,
      if (_entityId.text.trim().isNotEmpty) 'entity_id': _entityId.text.trim(),
    },
  );

  void _reload({int offset = 0}) => setState(() {
    _offset = offset;
    _page = _load();
  });

  Widget _filter(
    String label,
    String? value,
    String allLabel,
    Map<String, String> options,
    ValueChanged<String?> onChanged,
  ) => SizedBox(
    width: 220,
    child: DropdownButtonFormField<String?>(
      initialValue: value,
      isExpanded: true,
      decoration: InputDecoration(labelText: label),
      items: [
        DropdownMenuItem(value: null, child: Text(allLabel)),
        for (final entry in options.entries)
          DropdownMenuItem(value: entry.key, child: Text(entry.value)),
      ],
      onChanged: (selected) {
        onChanged(selected);
        _reload();
      },
    ),
  );

  @override
  Widget build(BuildContext context) => WebShell(
    portal: Portal.admin,
    route: '/admin/audit',
    title: 'Audit log',
    eyebrow: 'Quản trị',
    simulationLabel: null,
    children: [
      Wrap(
        spacing: 12,
        runSpacing: 12,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: [
          _filter(
            'Đối tượng',
            _entityType,
            'Mọi đối tượng',
            _entities,
            (value) => _entityType = value,
          ),
          _filter(
            'Thao tác',
            _action,
            'Mọi thao tác',
            _actions,
            (value) => _action = value,
          ),
          _filter('Vai trò', _role, 'Mọi vai trò', const {
            'ADMIN': 'ADMIN',
            'HOST': 'HOST',
          }, (value) => _role = value),
          SizedBox(
            width: 160,
            child: TextField(
              controller: _entityId,
              decoration: const InputDecoration(labelText: 'Mã đối tượng'),
              onSubmitted: (_) => _reload(),
            ),
          ),
          WebBtn('Lọc', onTap: _reload),
        ],
      ),
      const Gap(16),
      FutureBuilder<Map<String, dynamic>>(
        future: _page,
        builder: (context, snapshot) {
          if (snapshot.hasError) {
            return ApiErrorCard(
              error: snapshot.error!,
              onRetry: () => _reload(offset: _offset),
            );
          }
          final page = snapshot.data;
          if (page == null) return const LinearProgressIndicator();
          final rows = page['data'] is List
              ? (page['data'] as List).whereType<Map>().toList()
              : const <Map>[];
          final total = (page['total'] as num?)?.toInt() ?? rows.length;
          return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (rows.isEmpty)
                const AppCard(
                  child: MutedText('Không có thay đổi nào khớp bộ lọc.'),
                ),
              for (final row in rows)
                Padding(
                  padding: const EdgeInsets.only(bottom: 12),
                  child: _AuditRow(row: Map<String, dynamic>.from(row)),
                ),
              if (total > 0)
                Row(
                  children: [
                    MutedText(
                      '${_offset + 1}–'
                      '${(_offset + _pageSize).clamp(0, total)} / $total',
                    ),
                    const Spacer(),
                    TextButton(
                      onPressed: _offset == 0
                          ? null
                          : () => _reload(offset: _offset - _pageSize),
                      child: const Text('Trang trước'),
                    ),
                    TextButton(
                      onPressed: _offset + _pageSize >= total
                          ? null
                          : () => _reload(offset: _offset + _pageSize),
                      child: const Text('Trang sau'),
                    ),
                  ],
                ),
            ],
          );
        },
      ),
    ],
  );
}

class _AuditRow extends StatelessWidget {
  const _AuditRow({required this.row});

  final Map<String, dynamic> row;

  static String _value(Object? value) => switch (value) {
    null => '—',
    String() || num() || bool() => '$value',
    _ => jsonEncode(value),
  };

  /// `key: old → new` for every key that differs.
  List<String> get _changes {
    final old = row['old_value'] is Map ? row['old_value'] as Map : const {};
    final now = row['new_value'] is Map ? row['new_value'] as Map : const {};
    return [
      for (final key in {...old.keys, ...now.keys})
        if (jsonEncode(old[key]) != jsonEncode(now[key]))
          '$key: ${_value(old[key])} → ${_value(now[key])}',
    ];
  }

  @override
  Widget build(BuildContext context) {
    final action = '${row['action']}';
    final entity = '${row['entity_type']}';
    final at = DateTime.tryParse('${row['created_at']}');
    final actor =
        row['actor_name'] ?? row['actor_email'] ?? '#${row['actor_user_id']}';
    return AppCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          BoldText(
            '${_actions[action] ?? action} · '
            '${_entities[entity] ?? entity} #${row['entity_id']}',
          ),
          MutedText(
            '${at == null ? '' : '${formatVietnamTime(at)} ${formatChargingDate(vietnamWallTime(at))} · '}'
            '$actor · ${row['actor_role']}',
            size: 12,
          ),
          for (final change in _changes) MutedText(change, size: 12),
        ],
      ),
    );
  }
}
