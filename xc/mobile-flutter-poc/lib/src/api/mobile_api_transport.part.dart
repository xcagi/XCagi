part of 'mobile_api.dart';

abstract class _ApiTransportBase extends _ApiSessionCoreBase {
  _ApiTransportBase({
    super.config,
    super.sessionStore,
    super.httpClient,
    super.credentialCipher,
  });

  Future<MobileEnvelope<Map<String, Object?>>> mobileHealth() async {
    final json = await getJson(XcagiMobileEndpoints.health);
    return MobileEnvelope.fromJson(json, _asObjectMap);
  }

  Future<Map<String, Object?>> rootHealth() {
    return getJson(XcagiMobileEndpoints.rootHealth);
  }

  /// An authenticated LAN session keeps its original desktop during an outage.
  /// Before login, callers can still discover the cloud sign-in endpoint.
  Future<bool> preferCloudIfLanUnreachable() async {
    final generation = _authGeneration;
    final isEnterprise = MobileProductSkuConfig.isEnterprise(
      buildSku: MobileBuildConfig.productSku,
    );
    if (!isEnterprise) return false;
    final session = await loadSession();
    if (generation != _authGeneration) return false;
    if (session.serverMode.trim().toLowerCase() == 'cloud') return false;
    final host = session.fhdHost.trim();
    final localBase = session.localBaseUrl.trim();
    if (host.isEmpty && localBase.isEmpty) {
      await _updateSession((current) => current.copyWith(serverMode: 'cloud'),
          authGeneration: generation);
      _lastLanProbeAt = null;
      _lastLanProbeOk = null;
      return true;
    }
    final now = DateTime.now();
    if (_lastLanProbeAt != null &&
        _lastLanProbeOk == true &&
        now.difference(_lastLanProbeAt!) < const Duration(seconds: 15)) {
      return false;
    }
    final reachable = await probeLanHealth(host, baseUrl: localBase);
    if (generation != _authGeneration) return false;
    _lastLanProbeAt = now;
    _lastLanProbeOk = reachable;
    if (reachable ||
        session.hasAuth ||
        session.relayDesktopId.trim().isNotEmpty ||
        session.relaySessionToken.trim().isNotEmpty) {
      return false;
    }
    await _updateSession((current) => current.copyWith(serverMode: 'cloud'),
        authGeneration: generation);
    _lastLanProbeAt = null;
    _lastLanProbeOk = null;
    return true;
  }

  /// Probe LAN host `/api/health` with a short timeout (pairing-style).
  Future<bool> probeLanHealth(String hostWithPort,
      {String baseUrl = ''}) async {
    final host = hostWithPort.trim();
    final explicitBase = baseUrl.trim();
    if (host.isEmpty && explicitBase.isEmpty) return false;
    // A verified pairing base includes its scheme and proxy path. Only legacy
    // sessions without one use the host/port LAN fallback.
    final base = explicitBase.isNotEmpty
        ? (explicitBase.endsWith('/') ? explicitBase : '$explicitBase/')
        : MobileServerRouter(
            fhdHost: host,
            mode: MobileServerMode.lan,
            isEnterprise: true,
          ).lanReachableBaseUrl();
    HttpClientRequest? request;
    StreamSubscription<List<int>>? body;
    final drained = Completer<void>();
    var expired = false;
    Future<bool> probe() async {
      final opened =
          await _httpClient.openUrl('GET', Uri.parse('${base}api/health'));
      request = opened;
      if (expired) {
        opened.abort();
        await opened.close();
        return false;
      }
      opened.followRedirects = false;
      opened.headers.set(HttpHeaders.acceptHeader, 'application/json');
      opened.headers.set('X-XCAGI-Client', _config.clientPlatform);
      final response = await opened.close();
      body = response.listen((_) {}, onDone: () {
        if (!drained.isCompleted) drained.complete();
      }, onError: (Object error, StackTrace stack) {
        if (!drained.isCompleted) drained.completeError(error, stack);
      }, cancelOnError: true);
      if (expired) await body?.cancel();
      await drained.future;
      return !expired &&
          response.statusCode >= 200 &&
          response.statusCode < 300;
    }

    try {
      return await probe().timeout(const Duration(milliseconds: 900),
          onTimeout: () {
        expired = true;
        request?.abort();
        if (!drained.isCompleted) drained.complete();
        unawaited(body?.cancel().catchError((Object _) {}));
        return false;
      });
    } catch (_) {
      request?.abort();
      return false;
    }
  }

  MobileServerRouter serverRouterForSession(MobileSessionData session) {
    final mode = session.serverMode.trim().toLowerCase() == 'lan'
        ? MobileServerMode.lan
        : MobileServerMode.cloud;
    final host = session.fhdHost.trim();
    return MobileServerRouter(
      fhdHost: host.isEmpty ? '127.0.0.1' : host,
      mode: mode,
      isEnterprise: MobileProductSkuConfig.isEnterprise(
        buildSku: MobileBuildConfig.productSku,
      ),
    );
  }

  Future<String> resolveSessionBaseUrl() async => sessionBaseUrl(await loadSession());

  String sessionBaseUrl(MobileSessionData session) {
    final mode = session.serverMode.trim().toLowerCase();
    final host = session.fhdHost.trim();
    final configBase = _config.baseUrl.trim();
    final normalizedConfig =
        configBase.endsWith('/') ? configBase : '$configBase/';

    if (mode == 'lan') {
      final local = session.localBaseUrl.trim();
      if (local.isNotEmpty) {
        return local.endsWith('/') ? local : '$local/';
      }
      if (host.isNotEmpty) {
        return serverRouterForSession(session).fhdBaseUrl();
      }
    }

    // After LAN→cloud flip we still keep fhdHost; route to enterprise cloud base.
    if (mode == 'cloud' && host.isNotEmpty) {
      return serverRouterForSession(session).fhdBaseUrl();
    }

    // Tests / explicit XCAGI_MOBILE_BASE_URL keep configured base.
    return normalizedConfig;
  }

  /// Keep the saved login when the access JWT expires but refresh_token is
  /// still valid.
  /// 刷新失败的负缓存窗口：避免多个接口连续 401 时反复打 refresh 接口
  /// （既放大日志与限流压力，也会让 refresh token 被反复轮转/判重）。
  static const _authRefreshCooldown = Duration(seconds: 10);

  Future<bool> _refreshFhdAccessToken() async {
    final blockedUntil = _authRefreshBlockedUntil;
    if (blockedUntil != null && DateTime.now().isBefore(blockedUntil)) {
      return false;
    }
    if (_refreshInFlight != null) {
      return _refreshInFlight!;
    }
    final future = _refreshFhdAccessTokenImpl();
    _refreshInFlight = future;
    try {
      final refreshed = await future;
      if (!refreshed) {
        _authRefreshBlockedUntil = DateTime.now().add(_authRefreshCooldown);
      } else {
        _authRefreshBlockedUntil = null;
      }
      return refreshed;
    } finally {
      if (identical(_refreshInFlight, future)) {
        _refreshInFlight = null;
      }
    }
  }

  Future<bool> _refreshFhdAccessTokenImpl() async {
    final generation = _authGeneration;
    final session = await loadSession();
    final refresh = session.refreshToken.trim();
    if (refresh.isEmpty || generation != _authGeneration) {
      // 无 refresh token 时不重复清空会话；保持本地身份，由 UI 引导重新登录。
      return false;
    }
    bool ownsSession(MobileSessionData current) =>
        generation == _authGeneration &&
        current.refreshToken.trim() == refresh &&
        current.userId == session.userId &&
        current.username == session.username;
    try {
      final json = await _sendJsonRequest(
        method: 'POST',
        path: XcagiMobileEndpoints.authRefresh,
        body: {'refresh_token': refresh},
        allowAuthRefresh: false,
      );
      final envelope = MobileEnvelope.fromJson(json, _asObjectMap);
      if (!envelope.success) return false;
      final data = envelope.data;
      if (data == null || data.isEmpty) return false;
      final access = _readString(data, const ['access_token']);
      if (access.isEmpty) return false;
      var accepted = false;
      await _updateSession((current) {
        if (!ownsSession(current)) return null;
        accepted = true;
        return current.copyWith(
          accessToken: access,
          refreshToken: _firstNonBlank([
            _readString(data, const ['refresh_token']),
            current.refreshToken,
          ]),
          sessionId: _firstNonBlank([
            _readString(data, const ['session_id']),
            current.sessionId,
          ]),
        );
      }, authGeneration: generation);
      return accepted && generation == _authGeneration;
    } on MobileApiException catch (error) {
      if (error.statusCode == 401 && generation == _authGeneration) {
        final current = await _sessionStore.load().catchError(
              (_) => MobileSessionData.empty,
            );
        if (ownsSession(current)) await clearActiveAuth();
      }
      return false;
    } catch (_) {
      return false;
    }
  }

  Future<Map<String, Object?>> _sendJsonRequest({
    required String method,
    required String path,
    Map<String, String> query = const {},
    Map<String, Object?>? body,
    String? baseUrl,
    String? authToken,
    bool allowAuthRefresh = true,
    bool followRedirects = true,
    String? expectedConnectionBase,
    int? expectedAuthGeneration,
    String activeModId = '',
    int? expectedStatus,
  }) async {
    final generation = expectedAuthGeneration ?? _authGeneration;
    Future<Map<String, Object?>> perform() async {
      if (generation != _authGeneration) {
        throw const MobileApiException(
          statusCode: 409,
          message: '登录状态已变更，请重试',
          body: {},
        );
      }
      var effectiveBase = baseUrl;
      if (effectiveBase == null || effectiveBase.trim().isEmpty) {
        // Skip LAN→cloud flip for the health probe itself to avoid recursion.
        final isHealthProbe = path == XcagiMobileEndpoints.rootHealth ||
            path == XcagiMobileEndpoints.health;
        if (!isHealthProbe) {
          await preferCloudIfLanUnreachable();
        }
        effectiveBase = await resolveSessionBaseUrl();
      }
      final request = await _open(
        method,
        path,
        query: query,
        baseUrl: effectiveBase,
        authToken: authToken,
      );
      request.followRedirects =
          followRedirects && expectedConnectionBase == null;
      if (activeModId.isNotEmpty) {
        request.headers.set('X-XCAGI-Active-Mod-Id', activeModId);
      }
      final connectionChanged = expectedConnectionBase != null &&
          await resolveSessionBaseUrl() != expectedConnectionBase;
      if (generation != _authGeneration || connectionChanged) {
        unawaited(request.done.then<void>((_) {}, onError: (Object _) {}));
        request.abort();
        throw const MobileApiException(
          statusCode: 409,
          message: '登录状态已变更，请重试',
          body: {},
        );
      }
      if (body != null) {
        final bytes = utf8.encode(jsonEncode(body));
        request.contentLength = bytes.length;
        request.add(bytes);
      }
      final response =
          await _readJsonResponse(request, expectedStatus: expectedStatus,
              // Circle reads include a throttled upstream department sync.
              waitForSync: method == 'GET' && path == XcagiMobileEndpoints.circlePosts);
      final responseBase =
          expectedConnectionBase == null ? null : await resolveSessionBaseUrl();
      if (generation != _authGeneration ||
          (expectedConnectionBase != null &&
              responseBase != expectedConnectionBase)) {
        throw const MobileApiException(
          statusCode: 409,
          message: '登录状态已变更，请重试',
          body: {},
        );
      }
      return response;
    }

    try {
      return await perform();
    } on MobileApiException catch (error) {
      if (generation != _authGeneration ||
          !allowAuthRefresh ||
          !_isRetryableAuthError(error) ||
          MobileAuthHeaderPolicy.isPublicAuthWriteRequest(path)) {
        rethrow;
      }
      final refreshed = await _refreshFhdAccessToken();
      if (!refreshed || generation != _authGeneration) rethrow;
      return perform();
    }
  }

  /// 401 是标准登录失效；旧服务端在 Bearer 过期时会把 CSRF 校验失败误报为
  /// 403，这里兼容识别为可刷新错误，避免写接口在实际仍登录时表现为无权限。
  bool _isRetryableAuthError(MobileApiException error) {
    if (error.statusCode == 401) return true;
    if (error.statusCode != 403) return false;
    if (error.errorCode == 'UNAUTHORIZED') return true;
    return error.message.toLowerCase().contains('csrf');
  }

  Future<Map<String, Object?>> getJson(
    String path, {
    Map<String, String> query = const {},
  }) async {
    return _sendJsonRequest(method: 'GET', path: path, query: query);
  }

  Future<Map<String, Object?>> postJson(
    String path,
    Map<String, Object?> body, {
    Map<String, String> query = const {},
    String? baseUrl,
  }) async {
    return _sendJsonRequest(
      method: 'POST',
      path: path,
      query: query,
      body: body,
      baseUrl: baseUrl,
    );
  }

  Future<Map<String, Object?>> postModstoreJson(
    String path,
    Map<String, Object?> body, {
    Map<String, String> query = const {},
  }) async {
    return _sendJsonRequest(
      method: 'POST',
      path: path,
      query: query,
      body: body,
      baseUrl: _config.modstoreBaseUrl,
      allowAuthRefresh: false,
    );
  }

  Future<Map<String, Object?>> getModstoreJson(
    String path, {
    Map<String, String> query = const {},
  }) async {
    return _sendJsonRequest(
      method: 'GET',
      path: path,
      query: query,
      baseUrl: _config.modstoreBaseUrl,
      allowAuthRefresh: false,
    );
  }

  Future<Map<String, Object?>> putJson(
    String path,
    Map<String, Object?> body, {
    Map<String, String> query = const {},
  }) async {
    return _sendJsonRequest(
      method: 'PUT',
      path: path,
      query: query,
      body: body,
    );
  }

  Future<Map<String, Object?>> deleteJson(
    String path, {
    Map<String, String> query = const {},
  }) async {
    return _sendJsonRequest(method: 'DELETE', path: path, query: query);
  }

  Future<HttpClientRequest> _open(
    String method,
    String path, {
    Map<String, String> query = const {},
    String? baseUrl,
    String? authToken,
    MobileSessionData? requestSession,
  }) async {
    final uri = _buildUri(path, query, baseUrl: baseUrl);
    final request =
        await _httpClient.openUrl(method, uri).timeout(_config.timeout);
    request.headers.set(HttpHeaders.acceptHeader, 'application/json');
    request.headers.set(HttpHeaders.contentTypeHeader, 'application/json');
    request.headers.set('X-XCAGI-Client', _config.clientPlatform);
    request.headers.set('X-XCAGI-SKU', MobileBuildConfig.productSku);

    final session = requestSession ?? await loadSession();
    final explicitAuthorization = authToken?.trim() ?? '';
    if (explicitAuthorization.isNotEmpty) {
      request.headers.set(
        HttpHeaders.authorizationHeader,
        'Bearer $explicitAuthorization',
      );
    } else {
      final selectedBearer = _requestToken(session: session, url: uri);
      if (MobileAuthHeaderPolicy.shouldAttachSelectedBearer(
        isPublicAuthWriteRequest:
            MobileAuthHeaderPolicy.isPublicAuthWriteRequest(uri.toString()),
        callerAuthorization:
            request.headers.value(HttpHeaders.authorizationHeader) ?? '',
        selectedBearer: selectedBearer,
      )) {
        request.headers.set(
          HttpHeaders.authorizationHeader,
          'Bearer $selectedBearer',
        );
      }
    }
    final sessionId = session.sessionId.trim();
    if (sessionId.isNotEmpty) {
      request.headers.set('X-Session-ID', sessionId);
      request.headers.set(HttpHeaders.cookieHeader, 'session_id=$sessionId');
    }
    return request;
  }

  Uri _buildUri(String path, Map<String, String> query, {String? baseUrl}) {
    final normalizedPath = path.startsWith('/') ? path.substring(1) : path;
    final rawBase = baseUrl ?? _config.baseUrl;
    final base = Uri.parse(rawBase.endsWith('/') ? rawBase : '$rawBase/');
    final uri = base.resolve(normalizedPath);
    if (query.isEmpty) return uri;
    return uri.replace(queryParameters: {...uri.queryParameters, ...query});
  }

  Map<String, Object?> _withLocalAvatar(
    Map<String, Object?> json,
    String avatarSource,
  ) {
    final avatar = avatarSource.trim();
    if (avatar.isEmpty) return json;

    final data = _asObjectMap(json['data']);
    if (data.isEmpty) return json;
    final user = _asObjectMap(data['user']);
    if (user.isEmpty) return json;
    final existing =
        (user['avatar_url'] ?? user['avatar'] ?? '').toString().trim();
    if (existing.isNotEmpty) return json;

    return {
      ...json,
      'data': {
        ...data,
        'user': {...user, 'avatar_url': avatar},
      },
    };
  }

  String _requestToken({required MobileSessionData session, required Uri url}) {
    return MobileAuthHeaderPolicy.selectBearer(
      url: url.toString(),
      fhdToken: session.accessToken,
      marketToken: session.marketAccessToken,
      modstoreBaseUrl: _config.modstoreBaseUrl,
      enterpriseFhdBaseUrl: XcagiMobileTopology.fhdApiBaseUrl,
    );
  }

  Future<Map<String, Object?>> _readJsonResponse(
    HttpClientRequest request, {
    int? expectedStatus,
    bool waitForSync = false,
  }) async {
    final response = await request.close().timeout(waitForSync ? _config.timeout * 2 : _config.timeout);
    final text = await utf8.decodeStream(response).timeout(_config.timeout);
    final status = response.statusCode;
    Object? decoded;

    if (text.trim().isNotEmpty) {
      decoded = jsonDecode(text);
    }
    final body = _asObjectMap(decoded);
    if (status < 200 || status >= 300) {
      throw MobileApiException(
        statusCode: status,
        message: _errorMessageFromBody(body, status),
        body: body,
        errorCode: _errorCodeFromBody(body),
        retryAfterSeconds:
            _retryAfterSeconds(response.headers.value('retry-after'), body),
      );
    }
    if (expectedStatus != null && status != expectedStatus) {
      throw const MobileApiException(statusCode: 502, message: '原任务返回了未确认的回执', body: {});
    }
    return body;
  }
}

String _errorMessageFromBody(Map<String, Object?> body, int status) {
  final detail = _asObjectMap(body['detail']);
  final errorMap = _asObjectMap(body['error']);
  final candidates = <String>[
    (body['message'] ?? '').toString().trim(),
    (detail['message'] ?? '').toString().trim(),
    (body['detail'] is String ? body['detail'] : '').toString().trim(),
    (errorMap['message'] ?? '').toString().trim(),
    (body['error'] is String ? body['error'] : '').toString().trim(),
  ];
  for (final candidate in candidates) {
    if (candidate.isNotEmpty) return candidate;
  }
  return 'HTTP $status';
}

String _errorCodeFromBody(Map<String, Object?> body) {
  final direct = body['code'];
  if (direct is String && direct.trim().isNotEmpty) return direct.trim();
  final detail = _asObjectMap(body['detail']);
  final nested = detail['code'];
  if (nested is String && nested.trim().isNotEmpty) return nested.trim();
  final error = _asObjectMap(body['error']);
  final fromError = error['code'];
  if (fromError is String && fromError.trim().isNotEmpty) {
    return fromError.trim();
  }
  return '';
}

int? _retryAfterSeconds(String? headerValue, Map<String, Object?> body) {
  int? parse(Object? raw) {
    if (raw is int) return raw > 0 ? raw : null;
    if (raw is num) {
      final seconds = raw.toInt();
      return seconds > 0 ? seconds : null;
    }
    if (raw is String) {
      final seconds = int.tryParse(raw.trim());
      return seconds != null && seconds > 0 ? seconds : null;
    }
    return null;
  }

  final fromHeader = parse(headerValue);
  if (fromHeader != null) return fromHeader;
  return parse(body['retry_after']) ??
      parse(_asObjectMap(body['detail'])['retry_after']);
}
