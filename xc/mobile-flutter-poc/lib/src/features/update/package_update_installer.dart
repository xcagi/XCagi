import 'package:flutter/services.dart';

import '../../api/mobile_api.dart';
import '../../platform/external_url_launcher.dart';

abstract class PackageUpdateInstaller {
  Future<String> startPackageUpdate(MobileUpdateCheckResult result);
}

class PlatformPackageUpdateInstaller implements PackageUpdateInstaller {
  const PlatformPackageUpdateInstaller({
    MethodChannel channel = const MethodChannel('xcagi/update_installer'),
    this.launchStore = launchExternalUrl,
  }) : _channel = channel;

  final MethodChannel _channel;
  final ExternalUrlLauncher launchStore;

  @override
  Future<String> startPackageUpdate(MobileUpdateCheckResult result) async {
    if (result.usesStore) {
      final uri = result.channel.updateUri(result.downloadUrl);
      final name = result.channel.storeName;
      if (uri == null) throw FormatException('$name 更新地址无效');
      if (!await launchStore(uri)) throw StateError('无法打开 $name');
      return '已打开 $name';
    }
    final message = await _channel.invokeMethod<String>('startPackageUpdate', {
      'downloadUrl': result.downloadUrl,
      'targetVersionCode': result.targetVersionCode,
    });
    return (message ?? '').trim();
  }
}
