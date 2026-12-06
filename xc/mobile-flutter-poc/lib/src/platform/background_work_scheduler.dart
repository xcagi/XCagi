import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import '../api/mobile_api.dart';
import '../api/mobile_session_store.dart';

class PlatformBackgroundWorkScheduler {
  const PlatformBackgroundWorkScheduler({
    MethodChannel channel = const MethodChannel('xcagi/background_work'),
  }) : _channel = channel;

  final MethodChannel _channel;

  Future<void> cancelIosRefresh() async {
    if (defaultTargetPlatform != TargetPlatform.iOS) return;
    try {
      await _channel.invokeMethod<void>('cancel');
    } on MissingPluginException {
      return;
    }
  }

  Future<void> reconcile(MobileSessionData session, MobileApiClient api) async {
    await reconcileWithStatus(session, api);
  }

  /// A pending request is separate from the last matching, host-confirmed run.
  Future<Map<String, Object?>> reconcileWithStatus(
    MobileSessionData session, MobileApiClient api,
  ) async {
    try {
      final status = await _channel.invokeMapMethod<String, Object?>('reconcile', {
        if (defaultTargetPlatform == TargetPlatform.iOS) ...{
          'iosActiveRoute': api.sessionBaseUrl(session),
          'iosRefreshScope': {
            'user_id': session.userId,
            'session_id': session.sessionId,
            'account_kind': session.accountKind,
            'server_mode': session.serverMode,
            'fhd_host': session.fhdHost,
            'local_base_url': session.localBaseUrl,
            'relay_desktop_id': session.relayDesktopId,
            'legal_accepted_version': session.legalAcceptedVersion,
          },
        },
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
      return status ?? const {'available': false};
    } on MissingPluginException {
      return const {'available': false};
    }
  }
}
