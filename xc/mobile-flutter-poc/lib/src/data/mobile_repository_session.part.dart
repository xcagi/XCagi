part of 'mobile_repository.dart';

/// 企业端员工列表直接消费统一员工目录（与桌面端员工工作台、信息页同源），
/// 不再从 mod 编制里二次筛选。
ModInfo? _enterpriseDirectoryMod(List<Map<String, Object?>> rows) {
  final employees = <WorkflowEmployeeInfo>[];
  for (final row in rows) {
    final packId = (row['pack_id'] ?? '').toString().trim();
    if (packId.isEmpty) continue;
    final label = (row['label'] ?? packId).toString().trim().ifEmpty(packId);
    // 与桌面端一致：按通讯录顺序从头像池取图，避免整列撞图。
    final avatarIndex = employees.length % employeeAvatarPool.length;
    employees.add(WorkflowEmployeeInfo.fromJson({
      'id': packId,
      'label': label,
      'panel_title': label,
      'panel_summary': row['description'],
      'api_base_path': row['prompt_only'] == true ? '' : '/api/admin/employees/$packId',
      'phone_channel': 'admin-duty',
      'profile_source': row['runtime_kind'] ?? 'employee_pack',
      'market_avatar': employeeAvatarPool[avatarIndex],
    }));
  }
  if (employees.isEmpty) return null;
  return ModInfo(
    id: adminDutyModId,
    name: '企业员工',
    version: 'local',
    description: '${employees.length} 位 AI 员工，来自统一员工目录。',
    author: 'XCAGI',
    primary: true,
    industry: const ModIndustry(id: '企业', name: '企业'),
    avatarUrl: null,
    frontendMenu: const [],
    workflowEmployees: employees,
  );
}

abstract class _RepoSessionBase extends _RepoRootBase {
  _RepoSessionBase({super.client, super.imWebSocket});

  Future<MobileMeData> loadMe() async {
    final response = await _client.me();
    if (!response.success) {
      throw MobileRepositoryException(response.message.ifEmpty('账号信息加载失败'));
    }
    return MobileMeData.fromJson(response.data ?? const <String, Object?>{});
  }

  Future<MobileMeData> cachedMe() async {
    final session = await _client.loadSession();
    if (session.userId <= 0 && session.username.trim().isEmpty) {
      return MobileMeData.unknown;
    }
    final username = session.username.trim();
    return MobileMeData(
      user: MobileUserData(
        id: session.userId,
        username: username,
        displayName: username,
        email: '',
        role: session.accountKind,
        isActive: true,
        avatarUrl: session.localAvatarSource.trim().isEmpty
            ? null
            : session.localAvatarSource.trim(),
      ),
      permissions: const [],
      accountKind: session.accountKind,
      companyBrand: '',
      modIds: const [],
    );
  }

  // Serialize requests through their cache commit. A GET started before a write
  // cannot replace the write's receipt afterwards, including across repositories.
  static final _displayQueues = <String, Future<void>>{};

  Future<void> _requireDisplayScope(String expected) async {
    if (expected.isEmpty || expected != await _offlineScope()) {
      throw const MobileApiException(
          statusCode: 409, message: '账号或连接已切换，请重新加载会话', body: {});
    }
  }

  Future<T> _displayRequest<T>(String scope, Future<T> Function() request) async {
    final key = scope.split(':').last;
    final previous = _displayQueues[key];
    final release = Completer<void>();
    _displayQueues[key] = release.future;
    try {
      if (previous != null) await previous;
      await _requireDisplayScope(scope);
      final result = await request();
      await _requireDisplayScope(scope);
      return result;
    } finally {
      release.complete();
      if (identical(_displayQueues[key], release.future)) _displayQueues.remove(key);
    }
  }

  Future<List<Map<String, Object?>>> _readCachedDisplay(String scope) async {
    try {
      final store = await openOfflineStore(expectedScope: scope);
      if (store != null) return await store.cachedConversationDisplay();
    } catch (_) {
      // An unavailable display cache leaves the directory usable.
    }
    return const [];
  }

  Future<void> _cacheDisplay(String scope, List<Map<String, Object?>> rows,
      {bool replaceAll = false, String? resetId}) async {
    await _requireDisplayScope(scope);
    try {
      final store = await openOfflineStore(expectedScope: scope);
      await store?.cacheConversationDisplay(rows, replaceAll: replaceAll, resetId: resetId);
    } catch (_) {
      // The host already confirmed the operation. Disk failures never retry it.
    }
  }

  List<ConversationItem> _projectDisplay(
      List<ConversationItem> items, List<Map<String, Object?>> rows) {
    final byId = {for (final row in rows) row['conversation_id']: row};
    return _sortConversationItems([
      for (final item in items)
        if (byId[item.id] case final row?)
          item.withDisplayState(
            isPinned: _boolField(row, 'is_pinned', fallback: item.isPinned),
            isHidden: _boolField(row, 'is_hidden'),
            isFollowed: _boolField(row, 'is_followed', fallback: true),
            unreadCount: _intField(row, 'unread_count'),
          )
        else
          item,
    ]);
  }

  Future<List<ConversationItem>> loadConversations({
    bool adminMode = true,
    bool enterpriseMode = true,
  }) async {
    final scope = await _offlineScope();
    final previews = await _loadConversationListStates(
      _client,
      openStore: openOfflineStore,
    );
    final items = _fixedConversationItems(
      adminMode: adminMode,
      showCustomerService: enterpriseMode && !adminMode,
      states: previews,
    );
    if (adminMode || enterpriseMode) {
      items.addAll(_employeeConversationItems(
        await _loadModInfosOrCache(adminMode: adminMode),
        badgeText: null,
        badgeColor: null,
        states: previews,
      ));
    }

    return _displayRequest(scope, () async {
      try {
        final response = await _client.conversationStates();
        if (!response.success) {
          throw MobileRepositoryException(response.message.ifEmpty('会话展示状态加载失败'));
        }
        final rows = response.data;
        if (rows != null) {
          await _cacheDisplay(scope, rows, replaceAll: true);
          return _projectDisplay(items, rows);
        }
      } on MobileApiException catch (error) {
        // Older servers only expose the mutation endpoints.
        if (error.statusCode != 404) rethrow;
      }
      return _projectDisplay(items, await _readCachedDisplay(scope));
    });
  }

  Future<List<ConversationItem>> loadCachedConversations({
    bool adminMode = true,
    bool enterpriseMode = true,
  }) async {
    final scope = await _offlineScope();
    final conversationStates = await _loadConversationListStates(
      _client,
      openStore: openOfflineStore,
    );
    final fixed = _fixedConversationItems(
      adminMode: adminMode,
      showCustomerService: enterpriseMode && !adminMode,
      states: conversationStates,
    );

    if (adminMode || enterpriseMode) {
      fixed.addAll(_employeeConversationItems(
        await _loadCachedModInfos(adminMode: adminMode),
        badgeText: null,
        badgeColor: null,
        states: conversationStates,
      ));
    }
    final rows = await _readCachedDisplay(scope);
    await _requireDisplayScope(scope);
    return _projectDisplay(fixed, rows);
  }

  Future<List<ModInfo>> loadModInfos({bool adminMode = false}) async {
    final generation = _client.authGeneration;
    final session = await _client.loadSession();
    final base = await _client.resolveSessionBaseUrl();
    Future<void> requireScope() async {
      final current = await _client.loadSession();
      final currentBase = await _client.resolveSessionBaseUrl();
      if (generation != _client.authGeneration ||
          base != currentBase ||
          current.serverMode != session.serverMode ||
          current.fhdHost != session.fhdHost ||
          current.localBaseUrl != session.localBaseUrl) {
        throw const MobileApiException(
            statusCode: 409, message: '账号或连接已切换，请重新加载员工目录', body: {});
      }
    }

    Future<void> cache(List<ModInfo> mods) async {
      await requireScope();
      try {
        await _client.cacheModInfos(
            mods.map(_modInfoToCacheJson).toList(growable: false),
            authGeneration: generation,
            expectedSession: session,
            expectedBaseUrl: base);
      } catch (_) {/* A disk failure must not block the live directory. */}
      await requireScope();
    }

    await requireScope();
    AdminMobileHomeData? home;
    if (adminMode) {
      final response = await _client.adminHome();
      if (!response.success) {
        throw MobileRepositoryException(response.message.ifEmpty('移动数据加载失败'));
      }
      home = response.data ?? AdminMobileHomeData.empty();
      await requireScope();
    }
    MobileEnvelope<List<Map<String, Object?>>>? directory;
    var directoryServerUnavailable = false;
    try {
      directory = await _client.employeeDirectory();
    } on MobileApiException catch (error) {
      if (error.statusCode == 401 || error.statusCode == 403) rethrow;
      directoryServerUnavailable = error.statusCode >= 500 && error.statusCode < 600;
      directory = null;
    } catch (_) {
      directory = null;
    }
    final available = directory?.success == true;
    final mod = available ? _enterpriseDirectoryMod(directory?.data ?? const []) : null;
    if (home != null) {
      final mods = [_normalizeAdminDutyMod(home.toAdminModInfo(), mod)];
      if (directoryServerUnavailable) {
        // A partial live roster is not an authoritative directory snapshot.
        // Preserve the existing offline cache; do not expose it as live data.
        await requireScope();
      } else {
        await cache(mods);
      }
      return mods;
    }
    if (available) {
      final mods = mod == null ? <ModInfo>[] : [mod];
      await cache(mods);
      return mods;
    }

    await requireScope();
    final response = await _client.mobileMods();
    if (!response.success) {
      throw MobileRepositoryException(response.message.ifEmpty('AI 员工同步失败'));
    }
    final mods = _parseModInfos(response.data ?? const <String, Object?>{});
    await cache(mods);
    return mods;
  }

  Future<List<ModInfo>> _loadModInfosOrCache({required bool adminMode}) async {
    try {
      return await loadModInfos(adminMode: adminMode);
    } on MobileApiException catch (error) {
      if (error.statusCode == 401 ||
          error.statusCode == 403 ||
          error.statusCode == 409) {
        rethrow;
      }
      return _loadCachedModInfos(adminMode: adminMode);
    } catch (_) {
      return _loadCachedModInfos(adminMode: adminMode);
    }
  }

  Future<List<ModInfo>> _loadCachedModInfos({required bool adminMode}) async {
    final generation = _client.authGeneration;
    final session = await _client.loadSession();
    final base = await _client.resolveSessionBaseUrl();
    if (generation != _client.authGeneration) return const [];
    final mods = session.cachedModInfos
        .where((mod) => mod['_mobile_cache_base_url'] == base)
        .map(ModInfo.fromJson)
        .where((mod) => mod.id.trim().isNotEmpty || mod.name.trim().isNotEmpty)
        .toList(growable: false);
    if (adminMode) {
      // The canonical cached admin directory was already merged online.
      // Preserve its display entries without changing the live directory.
      return mods
          .map((mod) => _normalizeAdminDutyMod(
              mod, mod.id == adminDutyModId ? mod : null))
          .toList(growable: false);
    }
    return mods;
  }
}
