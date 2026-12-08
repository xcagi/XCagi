import 'package:flutter/foundation.dart';

import '../platform/credential_cipher.dart';
import 'mobile_session_store.dart';

/// 会话落盘加密装饰器。
///
/// 凭证字段（access/refresh/market/relay/fcm）在写入前统一经平台密钥库加密，
/// 读取时解密；`savedPassword` 已由 [MobileApiClient] 单独加密，避免二次加密。
class EncryptedMobileSessionStore implements MobileSessionStore {
  EncryptedMobileSessionStore(
    this._inner, {
    PlatformCredentialCipher? cipher,
  }) : _cipher = cipher ?? const PlatformCredentialCipher();

  static const encryptedPrefix = 'enc:v1:';

  final MobileSessionStore _inner;
  final PlatformCredentialCipher _cipher;

  @override
  Future<MobileSessionData> load() async {
    final data = await _inner.load();
    return data.copyWith(
      savedPassword: await _normalizedPassword(data.savedPassword),
      accessToken: await _decrypt(data.accessToken),
      refreshToken: await _decrypt(data.refreshToken),
      marketAccessToken: await _decrypt(data.marketAccessToken),
      marketRefreshToken: await _decrypt(data.marketRefreshToken),
      relaySessionToken: await _decrypt(data.relaySessionToken),
      fcmToken: await _decrypt(data.fcmToken),
      installationSecret: await _decrypt(data.installationSecret),
    );
  }

  @override
  Future<void> save(MobileSessionData data) async {
    await _inner.save(
      data.copyWith(
        accessToken: await _encrypt(data.accessToken),
        refreshToken: await _encrypt(data.refreshToken),
        marketAccessToken: await _encrypt(data.marketAccessToken),
        marketRefreshToken: await _encrypt(data.marketRefreshToken),
        relaySessionToken: await _encrypt(data.relaySessionToken),
        fcmToken: await _encrypt(data.fcmToken),
        installationSecret: await _encrypt(data.installationSecret),
      ),
    );
  }

  @override
  Future<void> clear() => _inner.clear();

  Future<String> _encrypt(String plain) async {
    if (plain.isEmpty || plain.startsWith(encryptedPrefix)) return plain;
    final encrypted = await _cipher.encrypt(plain);
    // 密钥库不可用时宁可不落盘，也不把凭证写成明文。
    return encrypted.startsWith(encryptedPrefix) ? encrypted : '';
  }

  // Early iOS builds returned the combined AES-GCM bytes as bare Base64.
  // Authenticating them with the original key distinguishes them from ordinary
  // legacy passwords/tokens which happen to be Base64.
  static final _base64 = RegExp(r'^[A-Za-z0-9+/]+={0,2}$');

  Future<String?> _legacyIosPlaintext(String stored) async {
    if (kIsWeb ||
        defaultTargetPlatform != TargetPlatform.iOS ||
        stored.length < 40 ||
        stored.length % 4 != 0 ||
        !_base64.hasMatch(stored)) {
      return null;
    }
    final plain = await _cipher.decrypt('$encryptedPrefix$stored');
    return plain.isEmpty ? null : plain;
  }

  Future<String> _normalizedPassword(String stored) async {
    return await _legacyIosPlaintext(stored) == null
        ? stored
        : '$encryptedPrefix$stored';
  }

  Future<String> _decrypt(String stored) async {
    if (stored.startsWith(encryptedPrefix)) return _cipher.decrypt(stored);
    return await _legacyIosPlaintext(stored) ?? stored;
  }
}
