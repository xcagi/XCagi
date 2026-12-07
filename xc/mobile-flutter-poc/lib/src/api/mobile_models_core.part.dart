// part 文件：信封与配置、用户资料模型。

part of 'mobile_models.dart';

class MobileEnvelope<T> {
  const MobileEnvelope({
    required this.success,
    required this.message,
    required this.data,
    required this.raw,
  });

  final bool success;
  final String message;
  final T? data;
  final Map<String, Object?> raw;

  factory MobileEnvelope.fromJson(
    Map<String, Object?> json,
    T Function(Object? value) decodeData,
  ) {
    return MobileEnvelope<T>(
      success: _readBool(json, const ['success', 'ok'], fallback: true),
      message: _readString(json, const ['message', 'error']),
      data: json.containsKey('data') ? decodeData(json['data']) : null,
      raw: json,
    );
  }
}

class MobileTaskSummary {
  const MobileTaskSummary({
    required this.taskId,
    required this.title,
    required this.status,
    required this.attentionState,
    required this.approvalRequired,
    required this.executionTarget,
    required this.progressPercent,
    required this.workspaceId,
    required this.conversationId,
    required this.updatedAt,
    this.approvalStatus = '',
    this.executionStatus = 'unknown',
    this.verificationStatus = 'unknown',
    this.deliveryStatus = 'unknown',
    this.activeModId = '',
    this.activeRunId = '',
    this.attempt,
    this.employeeIds = const [],
    this.employeeAssignments = const {},
    this.outcomeUncertain = false,
  });

  final String taskId;
  final String title;
  final String status;
  final String attentionState;
  final bool approvalRequired;
  final String approvalStatus;
  final String executionStatus;
  final String verificationStatus;
  final String deliveryStatus;
  final String executionTarget;
  final int progressPercent;
  final String workspaceId;
  final String conversationId;
  final String updatedAt;
  final String activeModId;
  final String activeRunId;
  final int? attempt;
  final List<String> employeeIds;
  final Map<String, List<String>> employeeAssignments;
  final bool outcomeUncertain;

  bool get resultNeedsReconciliation => outcomeUncertain || status == 'unknown';

  bool get needsApproval => !resultNeedsReconciliation &&
      (approvalRequired || attentionState == 'approval_required' || approvalStatus == 'pending');

  String get presentationStatus {
    if (resultNeedsReconciliation) return 'unknown';
    if (const {'cancelled', 'rejected', 'paused'}.contains(status)) return status;
    if (needsApproval) return 'waiting_approval';
    if (status == 'waiting_user') {
      return attentionState == 'input_required' ? 'waiting_input' : status;
    }
    // Read-only presentation of the host's independent phase facts.
    // Never use these labels as lifecycle transitions or control permissions.
    if (executionStatus == 'completed') {
      if (verificationStatus == 'running') return 'verifying';
      if (verificationStatus == 'failed') return 'verification_failed';
      if (const {'not_started', 'pending', 'inconclusive', 'blocked', 'unknown'}
          .contains(verificationStatus)) {
        return 'waiting_verification';
      }
      if (const {'passed', 'not_required'}.contains(verificationStatus)) {
        if (deliveryStatus == 'failed') return 'delivery_failed';
        if (const {'ready', 'pending'}.contains(deliveryStatus)) return 'waiting_delivery';
      }
    }
    return status;
  }

  String employeeStatus(String id) {
    if (resultNeedsReconciliation) return 'unknown';
    if (const {'paused', 'cancelled', 'failed', 'blocked', 'rejected', 'timed_out'}.contains(status)) return status;
    final own = employeeAssignments[id] ?? const <String>[];
    if (own.isEmpty) return employeeIds.length > 1 ? 'unknown' : presentationStatus;
    if (own.any((state) => const {'running', 'claimed', 'retrying'}.contains(state))) {
      return employeeIds.length == 1 && status == 'waiting_user' ? presentationStatus : 'running';
    }
    if (own.contains('waiting_user') && employeeIds.length == 1 &&
        const {'waiting_approval', 'waiting_input'}.contains(presentationStatus)) {
      return presentationStatus;
    }
    for (final state in ['waiting_approval', 'waiting_input', 'waiting_user', 'failed', 'blocked', 'pending']) {
      if (own.contains(state)) return state;
    }
    if (own.every((state) => state == 'completed')) return 'completed';
    if (own.every((state) => state == 'skipped')) return 'skipped';
    return 'unknown';
  }

  String get workspacePath => Uri(
        pathSegments: ['', 'workspaces', taskId],
        queryParameters: {
          'conversation': conversationId.isEmpty ? taskId : conversationId
        },
      ).toString();

  factory MobileTaskSummary.fromJson(Map<String, Object?> json) {
    final metadata = _readMap(json['metadata']);
    final dimensions = _readMap(metadata['state_dimensions']);
    String dimension(String key) {
      final value = json[key] ?? dimensions[key];
      return value is String && value.isNotEmpty ? value : 'unknown';
    }
    final ids = json['employee_ids'];
    final rows = json['employee_assignments'];
    final assignments = <String, List<String>>{};
    if (rows is List) {
      for (final row in rows.whereType<Map>()) {
        final id = row['employee_id'];
        final status = row['status'];
        if (id is String && id.isNotEmpty && status is String) {
          (assignments[id] ??= []).add(status);
        }
      }
    }
    return MobileTaskSummary(
      employeeIds: {...assignments.keys, if (ids is List) ...ids.whereType<String>()}.toList(growable: false),
      employeeAssignments: assignments,
      outcomeUncertain: json['outcome_uncertain'] == true ||
          metadata['reconciliation_required'] == true ||
          _readMap(metadata['recovery'])['state'] == 'manual_reconciliation_required',
      taskId: _readString(json, const ['task_id']),
      activeModId: _readString(json, const ['active_mod_id']),
      activeRunId: _readString(json, const ['active_run_id']),
      attempt: json['attempt'] is int ? json['attempt'] as int : null,
      title: _readString(json, const ['title']),
      status: _readString(json, const ['status']),
      attentionState: _readString(json, const ['attention_state']),
      approvalRequired: json['approval_required'] == true,
      approvalStatus: dimension('approval_status'),
      executionStatus: dimension('execution_status'),
      verificationStatus: dimension('verification_status'),
      deliveryStatus: dimension('delivery_status'),
      executionTarget: _readString(json, const ['execution_target']),
      progressPercent: _readInt(json, const ['progress_percent'], 0),
      workspaceId: _readString(json, const ['workspace_id']),
      conversationId: _readString(json, const ['conversation_id']),
      updatedAt: _readString(json, const ['updated_at']),
    );
  }
}

class MobileTaskListData {
  const MobileTaskListData({required this.items, required this.count});

  final List<MobileTaskSummary> items;
  final int count;

  factory MobileTaskListData.fromJson(Map<String, Object?> json) {
    final rawItems = json['items'];
    final items = rawItems is List
        ? rawItems
            .whereType<Map>()
            .map(
              (item) => MobileTaskSummary.fromJson(
                Map<String, Object?>.from(item),
              ),
            )
            .toList(growable: false)
        : const <MobileTaskSummary>[];
    return MobileTaskListData(
      items: items,
      count:
          _readInt(json, const ['count'], items.length).clamp(0, items.length),
    );
  }
}

class MobileDesktopDevice {
  const MobileDesktopDevice({
    required this.deviceId,
    required this.label,
    required this.platform,
    required this.online,
    required this.lastSeenAt,
  });

  final String deviceId;
  final String label;
  final String platform;
  final bool online;
  final String lastSeenAt;

  factory MobileDesktopDevice.fromJson(Map<String, Object?> json) {
    return MobileDesktopDevice(
      deviceId: _readString(json, const ['device_id']),
      label: _readString(json, const ['label']),
      platform: _readString(json, const ['platform']),
      online: _readBool(json, const ['online']),
      lastSeenAt: _readString(json, const ['last_seen_at']),
    );
  }
}

class MobileDesktopDeviceListData {
  const MobileDesktopDeviceListData({
    required this.items,
    required this.onlineCount,
    this.activeWebSessionCount = 0,
  });

  final List<MobileDesktopDevice> items;
  final int onlineCount;
  final int activeWebSessionCount;

  factory MobileDesktopDeviceListData.fromJson(Map<String, Object?> json) {
    final rawItems = json['items'];
    final rows = rawItems is List ? rawItems.whereType<Map>() : const <Map>[];
    final devices = <MobileDesktopDevice>[];
    var legacyActiveSessions = 0;
    for (final row in rows) {
      final item = Map<String, Object?>.from(row);
      if (item['presence_source'] == 'relay_poll') {
        devices.add(MobileDesktopDevice.fromJson(item));
      } else if (!item.containsKey('presence_source') && item['online'] == true) {
        // Older servers exposed page heartbeats in items.
        legacyActiveSessions++;
      }
    }
    return MobileDesktopDeviceListData(
      items: devices,
      onlineCount: devices.where((device) => device.online).length,
      activeWebSessionCount: _readInt(
        json, const ['active_web_session_count'], legacyActiveSessions,
      ),
    );
  }
}

class MobileAppConfigData {
  const MobileAppConfigData({
    required this.ok,
    required this.legalVersion,
    this.sku = '',
    required this.profilePage,
    required this.raw,
  });

  final bool ok;
  final String legalVersion;
  final String sku;
  final MobileProfilePageConfig profilePage;
  final Map<String, Object?> raw;

  factory MobileAppConfigData.empty() => const MobileAppConfigData(
        ok: false,
        legalVersion: '1',
        sku: '',
        profilePage: MobileProfilePageConfig.disabled(),
        raw: {},
      );

  factory MobileAppConfigData.fromJson(Map<String, Object?> json) {
    return MobileAppConfigData(
      ok: _readBool(json, const ['ok', 'success']),
      legalVersion: _readString(json, const ['legal_version']).ifEmpty('1'),
      sku: _readString(json, const ['sku']),
      profilePage: MobileProfilePageConfig.fromJson(
        _readMap(json['profile_page']),
      ),
      raw: json,
    );
  }
}

class MobileProfilePageConfig {
  const MobileProfilePageConfig({
    required this.enabled,
    required this.revision,
    required this.heroVariant,
    required this.headline,
    required this.subtitle,
    required this.statusReady,
    required this.statusSyncing,
    required this.primaryChip,
    required this.secondaryChip,
    required this.accent,
  });

  const MobileProfilePageConfig.disabled()
      : enabled = false,
        revision = '',
        heroVariant = 'glass',
        headline = '',
        subtitle = '',
        statusReady = '',
        statusSyncing = '',
        primaryChip = '',
        secondaryChip = '',
        accent = 'indigo';

  final bool enabled;
  final String revision;
  final String heroVariant;
  final String headline;
  final String subtitle;
  final String statusReady;
  final String statusSyncing;
  final String primaryChip;
  final String secondaryChip;
  final String accent;

  factory MobileProfilePageConfig.fromJson(Map<String, Object?> json) {
    return MobileProfilePageConfig(
      enabled: _readBool(json, const ['enabled']),
      revision: _readString(json, const ['revision']),
      heroVariant: _readString(json, const ['hero_variant']).ifEmpty('glass'),
      headline: _readString(json, const ['headline']),
      subtitle: _readString(json, const ['subtitle']),
      statusReady: _readString(json, const ['status_ready']),
      statusSyncing: _readString(json, const ['status_syncing']),
      primaryChip: _readString(json, const ['primary_chip']),
      secondaryChip: _readString(json, const ['secondary_chip']),
      accent: _readString(json, const ['accent']).ifEmpty('indigo'),
    );
  }
}

class MobileUserData {
  const MobileUserData({
    required this.id,
    required this.username,
    required this.displayName,
    required this.email,
    required this.role,
    required this.isActive,
    required this.avatarUrl,
  });

  final int id;
  final String username;
  final String displayName;
  final String email;
  final String role;
  final bool isActive;
  final String? avatarUrl;

  factory MobileUserData.fromJson(Map<String, Object?> json) {
    return MobileUserData(
      id: _readInt(json, const ['id'], 0),
      username: _readString(json, const ['username', 'name']),
      displayName: _readString(json, const ['display_name', 'displayName']),
      email: _readString(json, const ['email']),
      role: _readString(json, const ['role']),
      isActive: _readBool(json, const ['is_active'], fallback: true),
      avatarUrl: _readOptionalString(json, const ['avatar_url', 'avatar']),
    );
  }
}

class MobileMeData {
  const MobileMeData({
    required this.user,
    required this.permissions,
    required this.accountKind,
    required this.companyBrand,
    required this.modIds,
  });

  final MobileUserData? user;
  final List<String> permissions;
  final String accountKind;
  final String companyBrand;
  final List<String> modIds;

  static const unknown = MobileMeData(user: null, permissions: [],
      accountKind: '', companyBrand: '', modIds: []);

  factory MobileMeData.adminFallback({String avatarUrl = ''}) => MobileMeData(
        user: MobileUserData(
          id: 0,
          username: 'admin',
          displayName: 'XCAGI 企业版',
          email: '',
          role: 'admin',
          isActive: true,
          avatarUrl: avatarUrl.trim().isEmpty ? null : avatarUrl.trim(),
        ),
        permissions: const [],
        accountKind: 'admin',
        companyBrand: '',
        modIds: const [],
      );

  factory MobileMeData.fromJson(Map<String, Object?> json) {
    final userMap = _readMap(json['user']);
    return MobileMeData(
      user: userMap.isEmpty ? null : MobileUserData.fromJson(userMap),
      permissions: _readListValues(json['permissions'])
          .where((value) => value != null)
          .map((value) => '$value')
          .where((value) => value.trim().isNotEmpty)
          .toList(growable: false),
      accountKind: _readString(json, const ['account_kind']),
      companyBrand: _readString(json, const ['company_brand']),
      modIds: _readList(json['mods'])
          .map((mod) => _readString(mod, const ['id']))
          .where((id) => id.isNotEmpty)
          .toList(growable: false),
    );
  }

  String get displayName {
    return _firstNonBlank([
      user?.username ?? '',
      user?.displayName ?? '',
      companyBrand,
    ]);
  }

  String get avatarSource => user?.avatarUrl?.trim() ?? '';

  String get accountKindLabel {
    switch (accountKind.trim().toLowerCase()) {
      case 'admin':
      case 'admin_portal':
        return '账号';
      case 'enterprise':
        return '账号';
      case 'personal':
        return '个人账号';
      default:
        return displayName.isEmpty ? '未登录' : '账号';
    }
  }
}
