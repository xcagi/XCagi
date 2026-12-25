import 'package:flutter/services.dart';

import '../../api/mobile_api.dart';
import '../../platform/external_url_launcher.dart';

typedef UpdateDownloadProgress = void Function(
    int bytesDownloaded, int totalBytes);

abstract class PackageUpdateInstaller {
  Future<String> startPackageUpdate(
    MobileUpdateCheckResult result, {
    UpdateDownloadProgress? onProgress,
  });
}

class PlatformPackageUpdateInstaller implements PackageUpdateInstaller {
  const PlatformPackageUpdateInstaller({
    MethodChannel channel = const MethodChannel('xcagi/update_installer'),
    this.launchStore = launchExternalUrl,
  }) : _channel = channel;

  final MethodChannel _channel;
  final ExternalUrlLauncher launchStore;

  static UpdateDownloadProgress? _activeProgress;

  static Future<Object?> _onPlatformCall(MethodCall call) async {
    if (call.method != 'onDownloadProgress') {
      throw MissingPluginException(
          'Unexpected platform method: ${call.method}');
    }
    final progress = _activeProgress;
    final args = call.arguments;
    if (progress != null && args is Map) {
      progress(
        (args['bytesDownloaded'] as num?)?.toInt() ?? 0,
        (args['totalBytes'] as num?)?.toInt() ?? 0,
      );
    }
    return null;
  }

  @override
  Future<String> startPackageUpdate(
    MobileUpdateCheckResult result, {
    UpdateDownloadProgress? onProgress,
  }) async {
    if (result.usesStore) {
      final uri = result.channel.updateUri(result.downloadUrl);
      final name = result.channel.storeName;
      if (uri == null) throw FormatException('$name 更新地址无效');
      if (!await launchStore(uri)) throw StateError('无法打开 $name');
      return '已打开 $name';
    }
    _activeProgress = onProgress;
    _channel.setMethodCallHandler(_onPlatformCall);
    try {
      final message =
          await _channel.invokeMethod<String>('startPackageUpdate', {
        'downloadUrl': result.downloadUrl,
        'targetVersionCode': result.targetVersionCode,
      });
      return (message ?? '').trim();
    } finally {
      _activeProgress = null;
    }
  }
}
