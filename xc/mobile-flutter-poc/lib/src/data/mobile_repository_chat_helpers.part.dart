part of 'mobile_repository.dart';

abstract class _RepoHelpersBase extends _RepoPairingAuthBase {
  _RepoHelpersBase({
    super.client,
    super.imWebSocket,
  });

  Future<int> _loadCurrentUserId() async {
    try {
      return (await loadMe()).user?.id ?? 0;
    } catch (_) {
      return 0;
    }
  }

  List<ConversationItem> fallbackConversations({
    bool adminMode = true,
    bool enterpriseMode = true,
  }) {
    return _sortConversationItems([
      ..._fixedConversationItems(
        adminMode: adminMode,
        showCustomerService: enterpriseMode && !adminMode,
        states: _emptyConversationStates,
      ),
      if (adminMode) ...adminDutyRosterConversationItems(),
    ]);
  }

  Future<String> _relayIdForSuperEmployeeDispatch() async {
    final generation = _client.authGeneration;
    final session = await _client.loadSession();
    final storedRelayId = session.relayDesktopId.trim();
    final base = _client.sessionBaseUrl(session);
    final response = await _client.relayDesktops();
    await _requireChatScope(generation, base);
    if (!response.success) {
      throw MobileRepositoryException(response.message.ifEmpty('无法确认桌面端配对状态'));
    }
    final paired = _relayDesktopRows(response.data).where(_relayDesktopIsDispatchable);
    final candidates = paired.where((row) => _relayDesktopIsFresh(row) &&
        (storedRelayId.isEmpty || _stringField(row, 'relay_id') == storedRelayId)).toList();
    if (candidates.isEmpty) {
      throw const MobileRepositoryException('未找到已配对且在线的桌面端，请检查原电脑连接。');
    }
    if (candidates.length != 1) {
      throw const MobileRepositoryException('有多个可用桌面端，请先选择并绑定目标电脑。');
    }
    final desktop = candidates.single;
    final relayId = _stringField(desktop, 'relay_id');
    if (storedRelayId.isEmpty) {
      await _client.persistRelayBindingMeta(relayId, desktop, authGeneration: generation);
      await _requireChatScope(generation, base);
    }
    return relayId;
  }

  Future<String> _inflightRelayTask(String conversationId) async {
    final scope = await _offlineScope();
    final store = await openOfflineStore(expectedScope: scope);
    final task = await store?.inflightTaskId(conversationId.trim()) ?? '';
    return scope == await _offlineScope() ? task : '';
  }

  Future<Map<String, Object?>> _turnDispatch(String conversationId, String turnId) async {
    final scope = await _offlineScope();
    final store = await openOfflineStore(expectedScope: scope);
    final dispatch = await store?.turnDispatch(conversationId, turnId) ?? const <String, Object?>{};
    return scope == await _offlineScope() && dispatch['scope'] == scope.split(':').last ? dispatch : const {};
  }

  Future<Map<String, Object?>> _saveTurnDispatch(String conversationId, String turnId,
      {required String channel, required String baseUrl, String relayId = '',
      required Future<void> Function() requireScope}) async {
    final scope = await _offlineScope();
    final store = await openOfflineStore(expectedScope: scope);
    await requireScope();
    if (store == null || scope != await _offlineScope() || turnId.isEmpty) {
      throw const MobileRepositoryException('原任务标识暂不能保存，请恢复本机存储后再发送。');
    }
    final dispatch = <String, Object?>{'scope': scope.split(':').last, 'channel': channel,
      'base_url': baseUrl, 'connection_base': await _client.resolveSessionBaseUrl(),
      'relay_id': relayId, 'client_request_id': turnId};
    await requireScope();
    final claimed = await store.saveTurnDispatch(conversationId, turnId, dispatch);
    await requireScope();
    if (!claimed) {
      throw MobileApiException(statusCode: 409, errorCode: 'CHAT_RECEIPT_PENDING',
          message: '原任务已登记，请核对原回执，未重新派发。',
          body: {'turn_id': turnId, 'execution_state': 'unknown', 'requires_reconciliation': true});
    }
    return dispatch;
  }

  Future<void> _setInflightRelayTask(String conversationId, String taskId,
      {required Future<void> Function() requireScope}) async {
    final id = conversationId.trim();
    if (id.isEmpty) return;
    final scope = await _offlineScope();
    final store = await openOfflineStore(expectedScope: scope);
    await requireScope();
    if (scope != await _offlineScope()) return;
    await store?.setInflightTaskId(id, taskId);
  }

  Future<List<ChatMessage>> _loadCachedChat(String conversationId) async {
    final id = conversationId.trim();
    if (id.isEmpty) return const [];
    final scope = await _offlineScope();
    final store = await openOfflineStore(expectedScope: scope);
    if (store == null) return const [];
    final rows = await store.cachedMessages(id);
    if (scope != await _offlineScope()) return const [];
    // Legacy JSON/SQLite has no reliable backend owner: retain it on disk,
    // but never import it into a newly authenticated account's scoped cache.
    final messages = rows.map(_chatMessageFromCache).whereType<ChatMessage>().toList();
    final answeredTurns = messages.where((message) => message.role == ChatRole.assistant)
        .map((message) => message.turnId).toSet();
    return messages.expand((message) => [message,
      if (message.role == ChatRole.user && message.turnId.isNotEmpty && !answeredTurns.contains(message.turnId))
        ChatMessage(id: 'turn-${message.turnId}-assistant', conversationId: id,
            role: ChatRole.assistant, body: '原任务回执待核对，请读取原任务状态，勿重复提交。',
            timeText: message.timeText, turnId: message.turnId, status: ChatDeliveryStatus.pending)
    ]).toList();
  }

  Future<void> _requireChatScope(int generation, String base) async {
    final currentBase = await _client.resolveSessionBaseUrl();
    if (generation != _client.authGeneration || base != currentBase) {
      throw const MobileRepositoryException('账号或服务端已切换，请重新发送');
    }
  }

  Future<void> _cacheChatMessage(
    String conversationId, {
    required ChatRole role,
    required String body,
    String turnId = '',
    ChatDeliveryStatus status = ChatDeliveryStatus.sent,
    int? expectedAuthGeneration,
    String? expectedBaseUrl,
  }) async {
    final generation = expectedAuthGeneration ?? _client.authGeneration;
    if (expectedBaseUrl != null) {
      await _requireChatScope(generation, expectedBaseUrl);
    }
    final id = conversationId.trim();
    final text = body.trim();
    if (id.isEmpty || text.isEmpty) return;
    final now = DateTime.now();
    final timestampMs = now.millisecondsSinceEpoch;
    // 微秒 + 角色保证同一毫秒内写入的用户/助手消息不会互相覆盖。
    final messageId = turnId.isEmpty ? 'cache-${now.microsecondsSinceEpoch}-${role.name}' : 'turn-$turnId-${role.name}';
    final preview = _conversationPreviewForRole(role, text);
    final store = await openOfflineStore();
    if (expectedBaseUrl != null) {
      await _requireChatScope(generation, expectedBaseUrl);
    }
    if (generation != _client.authGeneration) return;
    if (store != null) {
      await store.appendMessage(id, {
        'id': messageId,
        'conversation_id': id,
        'role': role.name,
        'body': text,
        'time_text': now.toIso8601String(),
        'ts': timestampMs,
        'has_employee_profile': role == ChatRole.assistant,
        'status': status.name,
        'turn_id': turnId,
      });
      await store.saveConversationState(
        id,
        preview: preview,
        timestampMs: timestampMs,
      );
      return;
    }
  }
}
