import 'package:flutter/services.dart';

import '../api/mobile_api.dart';
import '../api/mobile_session_store.dart';

class PlatformBackgroundWorkScheduler {
  const PlatformBackgroundWorkScheduler({
    MethodChannel channel = const MethodChannel('xcagi/background_work'),
  }) : _channel = channel;

  final MethodChannel _channel;

  Future<void> reconcile(MobileSessionData session, MobileApiClient api) async {
    try {
      await _channel.invokeMethod<void>('reconcile', {
        'loggedIn': session.hasAuth,
        'autoSync': session.autoSync,
        'autoLanProbe': session.autoLanProbe,
        'host': session.fhdHost,
        'localBase': session.localBaseUrl,
        'cloudRoute': api.sessionBaseUrl(session.copyWith(serverMode: 'cloud')),
        'lanRoute': api.sessionBaseUrl(session.copyWith(serverMode: 'lan')),
        'probeRoute': session.localBaseUrl.trim().isNotEmpty
            ? session.localBaseUrl.trim()
            : (session.fhdHost.trim().isEmpty
                ? ''
                : api.serverRouterForSession(session).lanReachableBaseUrl()),
      });
    } on MissingPluginException {
      return;
    }
  }
}
