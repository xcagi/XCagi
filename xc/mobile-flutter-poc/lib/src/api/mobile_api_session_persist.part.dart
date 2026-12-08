part of 'mobile_api.dart';

abstract class _ApiSessionPersistBase extends _ApiTransportBase {
  _ApiSessionPersistBase({
    super.config,
    super.sessionStore,
    super.httpClient,
    super.credentialCipher,
  });

  Future<int?> persistLoginSession(
    Map<String, Object?>? data, {
    required String fallbackUsername,
    required String fallbackAccountKind,
    int? authGeneration,
  }) async {
    if (data == null || data.isEmpty) return null;
    final user = _asObjectMap(data['user']);
    final accessToken = _readString(data, const ['access_token']);
    final marketToken = _readString(data, const ['market_access_token']);
    if (accessToken.isEmpty && marketToken.isEmpty) return null;
    if (authGeneration != null && authGeneration != _authGeneration) {
      return null;
    }
    // Requests issued while login was pending still belong to the previous account.
    final generation = _beginAuthChange();
    await _updateSession((current) {
      // Replace the full credential snapshot, including absent optional tokens.
      var next = current.copyWith(
        accessToken: accessToken,
        refreshToken: _readString(data, const ['refresh_token']),
        sessionId: _readString(data, const ['session_id']),
        username: _readString(user, const [
          'username',
          'name',
        ]).ifEmpty(fallbackUsername),
        accountKind: _readString(data, const [
          'account_kind',
        ]).ifEmpty(fallbackAccountKind),
        personalPlan: data['personal_plan'] == true,
        userId: _readInt(user, const ['id'], 0),
        marketAccessToken: marketToken,
        marketRefreshToken: _readString(data, const ['market_refresh_token']),
      );
      if (current.userId != next.userId ||
          current.username != next.username ||
          (current.accountKind.isNotEmpty &&
              current.accountKind != next.accountKind)) {
        final cleared = _withoutActiveAuth(current);
        next = cleared.copyWith(
          accessToken: next.accessToken,
          refreshToken: next.refreshToken,
          sessionId: next.sessionId,
          username: next.username,
          accountKind: next.accountKind,
          personalPlan: next.personalPlan,
          userId: next.userId,
          marketAccessToken: next.marketAccessToken,
          marketRefreshToken: next.marketRefreshToken,
          savedUsername: '',
          savedPassword: '',
          rememberPassword: false,
        );
      }
      return next.copyWith(
        setupComplete: fallbackAccountKind.trim().toLowerCase() == 'admin' ||
            fallbackAccountKind.trim().toLowerCase() == 'admin_portal' ||
            next.setupComplete,
        serverMode: _preferredServerModeAfterLogin(next),
      );
    }, authGeneration: generation, invalidateConnectionScope: false);
    if (generation == _authGeneration) await registerDeviceTokenIfNeeded();
    return generation == _authGeneration ? generation : null;
  }

  @override
  Future<void> saveFcmToken(String token) async {
    final generation = _authGeneration;
    await super.saveFcmToken(token);
    if (generation == _authGeneration && token.trim().isNotEmpty) {
      await registerDeviceTokenIfNeeded(pushToken: token.trim());
    }
  }

  Future<void> registerDeviceTokenIfNeeded({
    String pushProvider = 'fcm',
    String? pushToken,
  }) async {
    try {
      await _syncPushBinding(pushProvider, pushToken, enabled: true);
    } catch (_) {
      // The authorized outbox remains available when the optional push transport is offline.
    }
  }

  Future<void> _syncPushBinding(
    String provider,
    String? pushToken, {
    required bool enabled,
  }) async {
    final generation = _authGeneration;
    MobileSessionData? reserved;
    await _updateSession(
      (current) {
        final token = (pushToken ?? current.fcmToken).trim();
        if (!current.hasAuth ||
            token.isEmpty ||
            (!enabled && current.installationSecret.isEmpty)) {
          return enabled ? null : _withoutActiveAuth(current);
        }
        final random = Random.secure();
        final secret = current.installationSecret.isNotEmpty
            ? current.installationSecret
            : base64Url.encode(List<int>.generate(32, (_) => random.nextInt(256)));
        final next = current.copyWith(
          fcmToken: token,
          installationSecret: secret,
          pushBindingSequence: current.pushBindingSequence + 1,
        );
        reserved = next;
        // Readers queued after logout must observe the cleared account even
        // while the optional device revocation waits for the network.
        return enabled ? next : _withoutActiveAuth(next);
      },
      authGeneration: generation,
      invalidateConnectionScope: false,
    );
    final session = reserved;
    if (session == null || generation != _authGeneration) return;
    try {
      final sending = _sendReservedPushBinding(session, provider, enabled, generation);
      await (enabled ? sending : sending.timeout(const Duration(seconds: 2)));
    } catch (_) {
      // The durable session transition already completed. The optional
      // transport can retry on the next authorized registration.
    }
  }

  Future<void> _sendReservedPushBinding(
    MobileSessionData session,
    String provider,
    bool enabled,
    int generation,
  ) async {
    final persisted = await _sessionStore.load();
    if (generation != _authGeneration ||
        persisted.installationSecret != session.installationSecret ||
        persisted.pushBindingSequence != session.pushBindingSequence) {
      return;
    }
    final base = sessionBaseUrl(session);
    final origin = Uri.parse(base).origin;
    final mac = await Hmac.sha256().calculateMac(
      utf8.encode('xcagi-push-binding-v1/$origin'),
      secretKey: SecretKey(base64Url.decode(session.installationSecret)),
    );
    if (generation != _authGeneration) return;
    final request = await _open(
      'POST',
      XcagiMobileEndpoints.devicesRegister,
      baseUrl: base,
      requestSession: session,
    );
    request.followRedirects = false;
    if (generation != _authGeneration) {
      unawaited(request.done.then<void>((_) {}, onError: (Object _) {}));
      request.abort();
      return;
    }
    final bytes = utf8.encode(
      jsonEncode({
        'fcm_token': session.fcmToken,
        'push_provider': provider,
        'push_token': session.fcmToken,
        'product_sku': MobileBuildConfig.productSku,
        'device_label': 'XCAGI Flutter Mobile',
        'installation_proof': base64Url.encode(mac.bytes).replaceAll('=', ''),
        'binding_sequence': session.pushBindingSequence,
        'binding_enabled': enabled,
      }),
    );
    request.contentLength = bytes.length;
    request.add(bytes);
    await _readJsonResponse(request);
  }

  @override
  Future<void> clearActiveAuth() {
    _beginAuthChange();
    return _syncPushBinding('fcm', null, enabled: false);
  }

  Future<void> persistRelayBindingMeta(
    String relayId,
    Map<String, Object?>? data, {
    int? authGeneration,
  }) async {
    final generation = authGeneration ?? _authGeneration;
    final cleanRelayId = relayId.trim().ifEmpty(_relayIdFromBindingData(data));
    if (cleanRelayId.isEmpty) return;
    final payload = data ?? const <String, Object?>{};
    final desktop = _asObjectMap(payload['desktop']);
    await _updateSession(
      (current) => current.copyWith(
        relayDesktopId: cleanRelayId,
        relayBaseUrl: _firstNonBlank([
          _readString(payload, const ['relay_base_url']),
          _readString(desktop, const ['relay_base_url']),
          current.relayBaseUrl,
        ]),
        localBaseUrl: _firstNonBlank([
          _readString(payload, const ['local_base_url']),
          _readString(desktop, const ['local_base_url']),
          current.localBaseUrl,
        ]),
        relaySessionToken: _firstNonBlank([
          _readString(payload, const ['session_token']),
          current.relaySessionToken,
        ]),
        relayAccountId: _firstNonBlank([
          _readString(payload, const ['account_id']),
          current.relayAccountId,
        ]),
        relayTenantId: _firstNonBlank([
          _readString(payload, const ['tenant_id']),
          current.relayTenantId,
        ]),
        relayPairedAt: _firstNonBlank([
          _readString(payload, const ['paired_at']),
          _readString(desktop, const ['paired_at']),
          current.relayPairedAt,
        ]),
      ),
      authGeneration: generation,
    );
  }

  Future<int?> persistPairingSession(
    Map<String, Object?>? data, {
    String hostWithPort = '',
    bool clearRelayDesktop = false,
    bool setupComplete = false,
    bool preserveActiveAuth = false,
    int? authGeneration,
  }) async {
    final payload = data ?? const <String, Object?>{};
    final access = _readString(payload, const ['access_token']);
    final generation = authGeneration ??
        (!preserveActiveAuth && access.isNotEmpty
            ? _beginAuthChange()
            : _authGeneration);
    final resolvedHost = hostWithPort.trim().ifEmpty(
          _hostPortFromPairingData(payload),
        );
    var shouldRegisterDevice = false;
    int? committedGeneration;
    await _updateSession((stored) {
      final current = !preserveActiveAuth && access.isNotEmpty
          ? _withoutActiveAuth(stored).copyWith(
              savedUsername: '', savedPassword: '', rememberPassword: false)
          : stored;
      var next = current;
      final user = _asObjectMap(payload['user']);
      if (!preserveActiveAuth && access.isNotEmpty) {
        next = next.copyWith(
          accessToken: access,
          refreshToken: _readString(payload, const ['refresh_token']),
          sessionId:
              _readString(payload, const ['session_id', 'session_token']),
          marketAccessToken:
              _readString(payload, const ['market_access_token']),
          marketRefreshToken:
              _readString(payload, const ['market_refresh_token']),
          username: _firstNonBlank([
            _readString(user, const ['username', 'display_name']),
            'mobile',
          ]),
          accountKind: _firstNonBlank([
            _readString(payload, const ['account_kind']),
            'enterprise',
          ]),
          personalPlan: payload['personal_plan'] == true,
          userId: _readInt(user, const ['id'], 0),
        );
      }
      if (access.isNotEmpty || preserveActiveAuth) {
        next = next.copyWith(
          relayBaseUrl: _firstNonBlank([
            _readString(payload, const ['relay_base_url']),
            current.relayBaseUrl,
          ]),
          localBaseUrl: _firstNonBlank([
            _readString(payload, const ['local_base_url']),
            current.localBaseUrl,
          ]),
          relaySessionToken: _firstNonBlank([
            _readString(payload, const ['session_token']),
            _readString(payload, const ['session_id']),
            current.relaySessionToken,
          ]),
          relayAccountId: _firstNonBlank([
            _readString(payload, const ['account_id']),
            current.relayAccountId,
          ]),
          relayTenantId: _firstNonBlank([
            _readString(payload, const ['tenant_id']),
            current.relayTenantId,
          ]),
          relayPairedAt: _firstNonBlank([
            _readString(payload, const ['paired_at']),
            current.relayPairedAt,
          ]),
        );
      }

      if (resolvedHost.isNotEmpty) {
        next = next.copyWith(
          fhdHost: resolvedHost,
          serverMode: 'lan',
          inflightRelayTasks: const <String, String>{},
        );
      }
      if (clearRelayDesktop) {
        next = next.copyWith(
          relayDesktopId: '',
          inflightRelayTasks: const <String, String>{},
        );
      }
      if (setupComplete) {
        next = next.copyWith(setupComplete: true);
      }
      shouldRegisterDevice = next.hasAuth;
      return next;
    },
        authGeneration: generation,
        invalidateConnectionScope: preserveActiveAuth || access.isEmpty,
        onCommitted: (value) => committedGeneration = value);
    if (committedGeneration == _authGeneration && shouldRegisterDevice) {
      await registerDeviceTokenIfNeeded();
    }
    return committedGeneration == _authGeneration ? committedGeneration : null;
  }

  Future<MobileEnvelope<Map<String, Object?>>> registerDevice(
    Map<String, Object?> body,
  ) async {
    final json = await postJson(XcagiMobileEndpoints.devicesRegister, body);
    return MobileEnvelope.fromJson(json, _asObjectMap);
  }
}
