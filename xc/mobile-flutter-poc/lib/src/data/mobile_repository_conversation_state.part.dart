part of 'mobile_repository.dart';

class _IndexedConversationItem {
  const _IndexedConversationItem({required this.index, required this.item});

  final int index;
  final ConversationItem item;
}

class _EmployeeConversationRef {
  const _EmployeeConversationRef({
    required this.modId,
    required this.employeeId,
  });

  final String modId;
  final String employeeId;
}

_EmployeeConversationRef? _employeeConversationRef(String raw) {
  final value = raw.trim();
  if (!value.startsWith('employee:')) return null;
  final parts = value.split(':');
  if (parts.length < 3) return null;
  final modId = parts[1].trim();
  final employeeId = parts[2].trim();
  if (modId.isEmpty || employeeId.isEmpty) return null;
  return _EmployeeConversationRef(modId: modId, employeeId: employeeId);
}

List<ConversationItem> _fixedConversationItems({
  required bool adminMode,
  required bool showCustomerService,
  required Map<String, _ConversationListState> states,
}) {
  final shortcuts = [
    (PinnedIds.assistant, ConversationType.pinnedAssistant,
        MobileConversationRuntimePolicy.assistantDisplayName(adminMode)),
    if (adminMode) ...[
      (PinnedIds.codex, ConversationType.pinnedCodex, '超级员工-Codex'),
      (PinnedIds.cursor, ConversationType.pinnedCursor, '超级员工-Cursor'),
      (PinnedIds.claude, ConversationType.pinnedClaude, '超级员工-Claude'),
      (PinnedIds.trae, ConversationType.pinnedTrae, '超级员工-Trae'),
    ],
    if (showCustomerService) (PinnedIds.cs, ConversationType.pinnedCs, '专属客服'),
  ];
  return [
    for (final (id, type, title) in shortcuts)
      ConversationItem(id: id, type: type, title: title,
        subtitle: states[id]?.preview ?? '', timestampText: states[id]?.timestampText ?? '',
        timestampMs: states[id]?.timestampMs ?? 0, isOnline: id != PinnedIds.assistant, isPinned: true),
  ];
}

class _ConversationListState {
  const _ConversationListState({
    required this.preview,
    required this.timestampMs,
  });

  final String preview;
  final int timestampMs;

  String get timestampText => _friendlyTimestampFromMillis(timestampMs);
}

Future<Map<String, _ConversationListState>> _loadConversationListStates(
  MobileApiClient client, {
  Future<MobileOfflineStore?> Function()? openStore,
}) async {
  final generation = client.authGeneration;
  final base = await client.resolveSessionBaseUrl();
  final result = <String, _ConversationListState>{};
  final store = await openStore?.call();
  if (store == null) return result;

  for (final entry in (await store.latestMessagePreviews()).entries) {
    final role = entry.value['role'] == ChatRole.user.name
        ? ChatRole.user
        : ChatRole.assistant;
    final preview = _conversationPreviewForRole(
      role,
      '${entry.value['body'] ?? ''}',
    );
    final timestampMs = _firstPositiveInt([entry.value['ts']]);
    if (preview.isEmpty && timestampMs <= 0) continue;
    final id = RegExp(r'^mobile-[0-9]+-[0-9a-f]+$').hasMatch(entry.key) ? PinnedIds.assistant : entry.key;
    if ((result[id]?.timestampMs ?? -1) >= timestampMs) continue;
    result[id] = _ConversationListState(
      preview: preview,
      timestampMs: timestampMs,
    );
  }
  if (generation != client.authGeneration ||
      base != await client.resolveSessionBaseUrl()) {
    return {};
  }
  return result;
}

String _conversationPreviewForRole(ChatRole role, String text) {
  final normalized = text.trim().replaceAll('\n', ' ').replaceAll('\r', ' ');
  if (normalized.isEmpty) return '';
  switch (role) {
    case ChatRole.user:
      return '我: $normalized';
    case ChatRole.assistant:
    case ChatRole.system:
      return normalized;
  }
}

int _firstPositiveInt(List<Object?> values) {
  for (final value in values) {
    if (value is int && value > 0) return value;
    if (value is num && value > 0) return value.toInt();
    if (value is String) {
      final parsed = int.tryParse(value.trim());
      if (parsed != null && parsed > 0) return parsed;
    }
  }
  return 0;
}

const _emptyConversationStates = <String, _ConversationListState>{};
