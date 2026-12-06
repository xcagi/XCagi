part of 'mobile_api.dart';

abstract class _ApiNavBase extends _ApiSessionPersistBase {
  _ApiNavBase({
    super.config,
    super.sessionStore,
    super.httpClient,
    super.credentialCipher,
  });

  Future<MobileEnvelope<AdminMobileHomeData>> adminHome() async {
    final json = await getJson(XcagiMobileEndpoints.adminHome);
    return MobileEnvelope.fromJson(
      json,
      (value) => AdminMobileHomeData.fromJson(_asObjectMap(value)),
    );
  }

  Future<MobileEnvelope<Map<String, Object?>>> home() async {
    final json = await getJson(XcagiMobileEndpoints.home);
    return MobileEnvelope.fromJson(json, _asObjectMap);
  }

  Future<MobileEnvelope<Map<String, Object?>>> platformShell() async {
    final json = await getJson(XcagiMobileEndpoints.platformShell);
    return MobileEnvelope.fromJson(json, _asObjectMap);
  }

  Future<MobileEnvelope<WalletBalanceData>> walletBalance() async {
    final json = await getJson(XcagiMobileEndpoints.walletBalance);
    return MobileEnvelope.fromJson(
      json,
      (value) => WalletBalanceData.fromJson(_asObjectMap(value)),
    );
  }

  Future<MobileEnvelope<Map<String, Object?>>> gitBranches() async {
    final json = await getJson(XcagiMobileEndpoints.gitBranches);
    return MobileEnvelope.fromJson(json, _asObjectMap);
  }


  Future<Map<String, Object?>> _releaseConfig(String sku, int? installedCode) {
    return getModstoreJson(
      XcagiMobileEndpoints.appConfig,
      query: {
        'platform': _config.clientPlatform,
        'sku': sku,
        if (installedCode != null && installedCode > 0)
          'current_version_code': installedCode.toString(),
      },
    );
  }

  Future<MobileAppConfigData> appConfig({
    int currentVersionCode = 0,
    String sku = MobileBuildConfig.productSku,
  }) async {
    int? code = currentVersionCode;
    if (code <= 0) {
      // Profile and legal settings are available even without package metadata.
      try {
        code = int.tryParse((await PackageInfo.fromPlatform()).buildNumber);
      } on Exception {
        code = null;
      }
    }
    final json = await _releaseConfig(sku, code);
    final data = MobileAppConfigData.fromJson(json);
    MobileProductSkuConfig.setRemoteSku(data.sku);
    return data;
  }

  Future<MobileUpdateCheckResult> checkForUpdate({
    int? currentVersionCode,
    String sku = MobileBuildConfig.productSku,
  }) async {
    final platform = _config.clientPlatform;
    final isIos = platform == 'ios';
    final isHarmony = platform == 'ohos';
    final package = isIos || currentVersionCode == null
        ? await PackageInfo.fromPlatform()
        : null;
    final installedCode =
        currentVersionCode ?? int.tryParse(package!.buildNumber) ?? 0;
    final json = await _releaseConfig(sku, installedCode);
    MobileProductSkuConfig.setRemoteSku(_readString(json, const ['sku']));

    if (isIos) {
      const channel = MobileUpdateChannel.appStore;
      final url = _readString(json, const ['app_store_url']);
      final version = _readString(json, const ['latest_ios_version_name']);
      final configured = channel.updateUri(url) != null && version.isNotEmpty;
      return MobileUpdateCheckResult(
        available: configured &&
            Version.parse(version) > Version.parse(package!.version),
        force: false,
        versionName: version,
        downloadUrl: url,
        raw: json,
        channelAvailable: configured,
        channel: channel,
      );
    }

    final channel = isHarmony
        ? MobileUpdateChannel.appGallery
        : MobileUpdateChannel.androidPackage;
    final target = _readInt(
      json,
      [isHarmony ? 'latest_harmony_version_code' : 'latest_android_version'],
      0,
    );
    final minimum = _readInt(
      json,
      [isHarmony ? 'min_harmony_version_code' : 'min_android_version'],
      0,
    );
    final url = _readString(
      json,
      [isHarmony ? 'app_gallery_url' : 'apk_download_url'],
    );
    final configured = (platform == 'android' || isHarmony) &&
        channel.updateUri(url) != null &&
        target > 0 &&
        minimum >= 0 &&
        minimum <= target;
    if (configured && installedCode <= 0) {
      throw StateError('无法读取当前应用构建号');
    }
    final available = configured && installedCode < target;
    final force = available && (installedCode < minimum ||
        _readBool(json, [isHarmony ? 'force_harmony_update' : 'force_update']));
    return MobileUpdateCheckResult(
      available: available,
      force: force,
      versionName: _readString(json, [
        isHarmony ? 'latest_harmony_version_name' : 'latest_android_version_name',
      ]).ifEmpty(target.toString()),
      downloadUrl: url,
      raw: json,
      targetVersionCode: target,
      channelAvailable: configured,
      channel: channel,
    );
  }

  Future<MobileEnvelope<Map<String, Object?>>> submitFeedback(
    String message, {
    String contact = '',
  }) async {
    final json = await postModstoreJson(XcagiMobileEndpoints.appFeedback, {
      'message': message.trim(),
      'contact': contact.trim(),
      'app_version': MobileBuildConfig.versionName,
      'sku': MobileBuildConfig.productSku,
      'platform': _config.clientPlatform,
    });
    return MobileEnvelope.fromJson(json, _asObjectMap);
  }

  Future<MobileEnvelope<MobileNavMenuData>> navMenu() async {
    final json = await getJson(XcagiMobileEndpoints.navMenu);
    return MobileEnvelope.fromJson(
      json,
      (value) => MobileNavMenuData.fromJson(_asObjectMap(value)),
    );
  }

  Future<MobileEnvelope<PendingNotificationsData>> notificationInbox({
    int limit = 50,
    int? beforeId,
  }) async {
    final json = await getJson(XcagiMobileEndpoints.notificationsInbox, query: {
      'limit': '$limit',
      if (beforeId != null) 'before_id': '$beforeId',
    });
    return MobileEnvelope.fromJson(json, (value) => PendingNotificationsData.fromJson(_asObjectMap(value)));
  }

  Future<MobileEnvelope<PendingNotification>> markNotificationRead(int id) async {
    final json = await postJson(XcagiMobileEndpoints.notificationRead(id), {});
    return MobileEnvelope.fromJson(json, (value) => PendingNotification.fromJson(_asObjectMap(value)));
  }

  Future<MobileEnvelope<PendingNotificationsData>> pendingNotifications({
    int limit = 50,
  }) async {
    final json = await getJson(
      XcagiMobileEndpoints.notificationsPending,
      query: {'limit': '$limit'},
    );
    return MobileEnvelope.fromJson(
      json,
      (value) => PendingNotificationsData.fromJson(_asObjectMap(value)),
    );
  }

}
