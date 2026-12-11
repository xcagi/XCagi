part of 'mobile_api.dart';

abstract class _ApiSessionCoreBase extends _ApiRootBase {
  _ApiSessionCoreBase({
    super.config,
    super.sessionStore,
    super.httpClient,
    super.credentialCipher,
  });

  Future<MobileSessionData> loadSession({bool forceReload = false}) async {
    Future<void> pending;
    do {
      pending = _sessionWrites;
      await pending;
    } while (!identical(pending, _sessionWrites));
    final generation = _authGeneration;
    if (!forceReload &&
        (_lastSession.hasAuth ||
            _lastSession.hasIdentity ||
            _lastSession.cachedModInfos.isNotEmpty)) {
      return _withConfigDefaults(_lastSession);
    }
    final stored = await _sessionStore.load().catchError(
          (_) => MobileSessionData.empty,
        );
    final decodedStored = await _decodeSavedCredential(stored);
    if (!identical(pending, _sessionWrites)) {
      return loadSession(forceReload: forceReload);
    }
    if (generation != _authGeneration) return _lastSession;
    final session = _withConfigDefaults(decodedStored);
    if (_externalConnectionChanged(session)) {
      _traceChatScopeChange(_lastSession, session, 'external_reload');
      _beginAuthChange();
    }
    _rememberSession(session);
    return session;
  }

  bool _externalConnectionChanged(MobileSessionData current) =>
      _lastSessionGeneration == _authGeneration &&
      _lastSession.hasAuth &&
      current.hasAuth &&
      _connectionIdentity(_lastSession) != _connectionIdentity(current);

  Future<void> _updateSession(
    MobileSessionData? Function(MobileSessionData current) update, {
    int? authGeneration,
    bool passwordIsPlaintext = false,
    bool invalidateConnectionScope = true,
    void Function(int generation)? onCommitted,
  }) {
    final generation = authGeneration ?? _authGeneration;
    Future<void> commit() async {
      if (generation != _authGeneration) return;
      // A temporarily locked keychain must not turn a settings update into a
      // replacement of the existing on-disk credentials with an empty session.
      final current = await _sessionStore.load();
      if (generation != _authGeneration) return;
      final visibleCurrent = _withConfigDefaults(current);
      if (_externalConnectionChanged(visibleCurrent)) {
        final refreshed = await _decodeSavedCredential(visibleCurrent);
        if (generation != _authGeneration) return;
        _traceChatScopeChange(_lastSession, refreshed, 'external_write');
        _beginAuthChange();
        _rememberSession(refreshed);
        throw StateError('连接已变更，请在当前连接重试');
      }
      final candidate = update(current);
      if (candidate == null) return;
      var stored = candidate;
      if (_connectionIdentity(current) != _connectionIdentity(stored)) {
        stored = stored.copyWith(syncCursor: 0, lastSyncAt: '');
      }
      if (stored.savedPassword.isNotEmpty &&
          (passwordIsPlaintext ||
              !stored.savedPassword.startsWith('enc:v1:'))) {
        try {
          stored = stored.copyWith(
            savedPassword: await _encodeSavedCredential(stored.savedPassword),
          );
        } catch (_) {
          stored = stored.copyWith(
            savedUsername: '',
            savedPassword: '',
            rememberPassword: false,
            autoLogin: false,
          );
        }
      }
      if (generation != _authGeneration) return;
      await _sessionStore.save(stored);
      final visible = await _decodeSavedCredential(stored);
      if (generation == _authGeneration) {
        // The same login can change enterprise or backend. Fence the old
        // view and all outstanding calls before publishing the new session.
        // Login/pairing that replaces credentials already starts an epoch.
        if (invalidateConnectionScope &&
            _credentialIdentity(current) == _credentialIdentity(stored) &&
            _connectionIdentity(current) != _connectionIdentity(stored)) {
          _traceChatScopeChange(current, stored, 'local_write');
          _beginAuthChange();
        }
        onCommitted?.call(_authGeneration);
        _rememberSession(visible);
      }
    }

    final write = _sessionWrites.then((_) => FileMobileSessionStore.withWorkerWritesPaused(commit));
    // Keep later logout/login writes ordered even when an earlier write fails.
    _sessionWrites = write.catchError((Object _) {});
    return write;
  }

  Object _credentialIdentity(MobileSessionData session) => (
        session.userId,
        session.accessToken,
        session.sessionId,
        session.marketAccessToken,
      );

  Object _connectionIdentity(MobileSessionData session) {
    final host = session.fhdHost.trim();
    final localBase = session.localBaseUrl.trim();
    final mode = session.serverMode.trim().toLowerCase();
    // A legacy unset mode with no LAN destination already uses the configured
    // cloud backend. Persisting the default must not revoke the request that
    // triggered normalization (including a login or token refresh).
    final effectiveMode =
        mode.isEmpty && host.isEmpty && localBase.isEmpty ? 'cloud' : mode;
    return (
      session.accountKind,
      session.relayAccountId,
      session.relayTenantId,
      effectiveMode,
      host,
      localBase,
      session.relayBaseUrl.trim(),
    );
  }

  // Opt-in diagnostics for #2585: fixed labels and booleans only; never
  // emit connection addresses, credentials, account/tenant IDs or payloads.
  void _traceChatScopeChange(MobileSessionData before, MobileSessionData after,
      String source) {
    if (!const bool.fromEnvironment('XCAGI_MOBILE_CHAT_DIAG')) return;
    final route = before.serverMode.trim().toLowerCase() !=
        after.serverMode.trim().toLowerCase();
    final identity = before.accountKind != after.accountKind ||
        before.relayAccountId != after.relayAccountId ||
        before.relayTenantId != after.relayTenantId;
    final endpoint = before.fhdHost.trim() != after.fhdHost.trim() ||
        before.localBaseUrl.trim() != after.localBaseUrl.trim() ||
        before.relayBaseUrl.trim() != after.relayBaseUrl.trim();
    debugPrint('XCAGI_CHAT_DIAG event=scope_changed source=$source '
        'route=$route identity=$identity endpoint=$endpoint '
        'generation=${_authGeneration + 1}');
  }

  int _beginAuthChange() {
    _refreshInFlight = null;
    _authRefreshBlockedUntil = null;
    final generation = ++_authGeneration;
    if (const bool.fromEnvironment('XCAGI_MOBILE_CHAT_DIAG')) {
      debugPrint('XCAGI_CHAT_DIAG event=generation_advanced generation=$generation');
    }
    return generation;
  }

  int get authGeneration => _authGeneration;

  /// Invalidate requests from earlier login attempts before issuing a new one.
  int beginLoginAttempt() => _beginAuthChange();

  /// Persist a session mutation while keeping the in-memory snapshot fresh.
  ///
  /// Callers must use this instead of `sessionStore.save(...)`: writing to the
  /// store directly leaves `loadSession()` serving a stale cached session, so
  /// consecutive mutations (e.g. caching the user message then the assistant
  /// reply) silently overwrite each other.
  Future<void> saveSession(MobileSessionData session, {int? authGeneration}) =>
      _updateSession((stored) {
        final current = _withConfigDefaults(stored);
        if (session.accessToken != current.accessToken ||
            session.refreshToken != current.refreshToken ||
            session.sessionId != current.sessionId ||
            session.userId != current.userId ||
            session.username != current.username ||
            session.marketAccessToken != current.marketAccessToken ||
            session.marketRefreshToken != current.marketRefreshToken) {
          return null;
        }
        return session;
      }, authGeneration: authGeneration, passwordIsPlaintext: true);

  Future<MobileSessionData> _decodeSavedCredential(
    MobileSessionData session,
  ) async {
    final stored = session.savedPassword;
    if (stored.isEmpty) return session;
    if (!stored.startsWith('enc:v1:')) return session;
    final decoded =
        await _credentialCipher.decrypt(stored).catchError((_) => '');
    if (decoded == stored) return session;
    return session.copyWith(savedPassword: decoded);
  }

  Future<String> _encodeSavedCredential(String password) async {
    if (password.isEmpty) return '';
    final encrypted = await _credentialCipher.encrypt(password);
    if (!encrypted.startsWith('enc:v1:') ||
        encrypted.length <= 'enc:v1:'.length ||
        encrypted == password) {
      throw StateError('当前设备无法安全保存密码');
    }
    return encrypted;
  }

  void _rememberSession(MobileSessionData session) {
    _lastSession = session;
    _lastSessionGeneration = _authGeneration;
    if (!_sessionChanges.isClosed) {
      _sessionChanges.add(session);
    }
  }

  Future<String> resolvedLocalAvatarSource() async =>
      (await loadSession()).localAvatarSource.trim();

  Future<void> saveLocalProfile({
    required String displayName,
    required String avatarSource,
  }) async {
    final cleanName = displayName.trim();
    await _updateSession(
      (current) => current.copyWith(
        username: cleanName.isEmpty ? current.username : cleanName,
        localAvatarSource: avatarSource.trim(),
      ),
    );
  }

  Future<void> saveLoginPreferences({
    required String username,
    required String password,
    required bool rememberPassword,
    required bool autoLogin,
    int? authGeneration,
  }) async {
    await _updateSession(
      (current) => current.copyWith(
        savedUsername: rememberPassword ? username.trim() : '',
        savedPassword: rememberPassword ? password : '',
        rememberPassword: rememberPassword,
        autoLogin: rememberPassword && autoLogin,
      ),
      authGeneration: authGeneration,
      passwordIsPlaintext: true,
    );
  }

  Future<void> saveLocalSettings({
    String? themeMode,
    bool? biometricEnabled,
    String? serverMode,
  }) async {
    await _updateSession((current) {
      var next = current;
      final rawTheme = themeMode;
      if (rawTheme != null) {
        next = next.copyWith(
          themeMode: rawTheme.trim().isEmpty ? 'system' : rawTheme.trim(),
        );
      }
      if (biometricEnabled != null) {
        next = next.copyWith(biometricEnabled: biometricEnabled);
      }
      if (serverMode != null) {
        final normalized = serverMode.trim().toLowerCase();
        next = next.copyWith(serverMode: normalized == 'lan' ? 'lan' : 'cloud');
      }
      return next;
    });
  }

  Future<void> saveLegalAcceptedVersion(String version) async {
    await _updateSession(
        (current) => current.copyWith(legalAcceptedVersion: version.trim()));
  }

  Future<void> saveSetupComplete(bool complete) async {
    await _updateSession(
        (current) => current.copyWith(setupComplete: complete));
  }

  Future<void> saveFcmToken(String token) async {
    await _updateSession((current) => current.copyWith(fcmToken: token.trim()));
  }

  Future<void> saveAutoLanProbe(bool enabled) async {
    await _updateSession((current) => current.copyWith(autoLanProbe: enabled));
  }

  Future<void> saveSyncState({
    int? syncCursor,
    int? expectedCursor,
    String? lastSyncAt,
    bool? autoSync,
    int? authGeneration,
  }) async {
    await _updateSession((current) {
      var next = current;
      if (expectedCursor != null && current.syncCursor != expectedCursor) {
        throw StateError('本设备同步进度已更新，请重新同步');
      }
      if (syncCursor != null) {
        next = next.copyWith(syncCursor: syncCursor < 0 ? 0 : syncCursor);
      }
      if (lastSyncAt != null) {
        next = next.copyWith(lastSyncAt: lastSyncAt.trim());
      }
      if (autoSync != null) {
        next = next.copyWith(autoSync: autoSync);
      }
      return next;
    }, authGeneration: authGeneration);
  }

  Future<void> saveWalletBalanceJson(String json) async {
    await _updateSession(
        (current) => current.copyWith(walletBalanceJson: json.trim()));
  }

  MobileSessionData _withoutActiveAuth(MobileSessionData current) =>
      current.copyWith(
        allowCredentialBootstrap: false,
        accessToken: '',
        refreshToken: '',
        sessionId: '',
        username: '',
        accountKind: '',
        personalPlan: false,
        userId: 0,
        localAvatarSource: '',
        marketAccessToken: '',
        marketRefreshToken: '',
        relayDesktopId: '',
        relayBaseUrl: '',
        localBaseUrl: '',
        relaySessionToken: '',
        relayAccountId: '',
        relayTenantId: '',
        relayPairedAt: '',
        inflightRelayTasks: const <String, String>{},
        walletBalanceJson: '',
        syncCursor: 0,
        lastSyncAt: '',
        setupComplete: false,
        autoLogin: false,
        cachedChatMessages: const <String, List<Map<String, Object?>>>{},
        conversationListStates: const <String, Map<String, Object?>>{},
        cachedModInfos: const <Map<String, Object?>>[],
      );

  Future<void> clearActiveAuth() async {
    final generation = _beginAuthChange();
    await _updateSession(_withoutActiveAuth, authGeneration: generation);
  }

  Future<void> cacheModInfos(
    List<Map<String, Object?>> mods, {
    int? authGeneration,
    MobileSessionData? expectedSession,
    String? expectedBaseUrl,
  }) async {
    await _updateSession((stored) {
      final current = _withConfigDefaults(stored);
      if (expectedSession != null &&
          (current.serverMode != expectedSession.serverMode ||
              current.fhdHost != expectedSession.fhdHost ||
              current.localBaseUrl != expectedSession.localBaseUrl)) {
        return null;
      }
      return stored.copyWith(
          cachedModInfos: mods
              .map((mod) => {
                    ...mod,
                    if (expectedBaseUrl != null)
                      '_mobile_cache_base_url': expectedBaseUrl,
                  })
              .toList(growable: false));
    }, authGeneration: authGeneration);
  }

  MobileSessionData _withConfigDefaults(MobileSessionData session) {
    // Bootstrap a new client only. An identified or switched session owns
    // its credentials across services, including deliberately empty tokens.
    if (_authGeneration != 0 ||
        !session.allowCredentialBootstrap ||
        session.hasAuth ||
        session.userId > 0 ||
        session.username.trim().isNotEmpty ||
        session.accountKind.trim().isNotEmpty ||
        session.sessionId.trim().isNotEmpty ||
        session.refreshToken.trim().isNotEmpty ||
        session.marketRefreshToken.trim().isNotEmpty) {
      return session;
    }
    return session.mergePreferNonBlank(MobileSessionData(
      accessToken: _config.accessToken,
      sessionId: _config.sessionId,
      marketAccessToken: _config.marketAccessToken,
      marketRefreshToken: _config.marketRefreshToken,
      localAvatarSource: _config.localAvatarSource,
      // A build hint is never an authenticated account's paired desktop.
    ));
  }
}
