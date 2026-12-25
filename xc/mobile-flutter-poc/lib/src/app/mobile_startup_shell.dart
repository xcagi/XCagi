import 'dart:async';

import 'package:flutter/material.dart';

import '../api/mobile_api.dart';
import '../api/mobile_models.dart';
import '../api/mobile_session_store.dart';
import '../data/mobile_repository.dart';
import '../data/mobile_repository_scope.dart';
import '../features/about/about_screen.dart';
import '../features/approval/approval_screens.dart';
import '../features/auth/auth_screen.dart';
import '../features/bridge/bridge_screen.dart';
import '../features/business/business_screens.dart';
import '../features/chat/chat_screen.dart';
import '../features/circle/ai_circle_screen.dart';
import '../features/connect/connect_screen.dart';
import '../features/contacts/contacts_screen.dart';
import '../features/contacts/employee_profile_screen.dart';
import '../features/contacts/employee_questions_screen.dart';
import '../features/contacts/fixed_partner_profile_screen.dart';
import '../features/cs/admin_cs_console_screen.dart';
import '../features/cs/cs_chat_screen.dart';
import '../features/finance/longtail_screen.dart';
import '../features/groups/ai_group_screens.dart';
import '../features/im/im_messenger_screen.dart';
import '../features/legal/legal_consent_screen.dart';
import '../features/market/market_list_screen.dart';
import '../features/notifications/notification_list_screen.dart';
import '../features/onboarding/mobile_onboarding_screen.dart';
import '../features/scan/scan_qr_screen.dart';
import '../features/settings/settings_screen.dart';
import '../features/shell/home_shell.dart';
import '../features/tools/ocr_screen.dart';
import '../features/webview/desktop_tool_webview_screen.dart';
import '../models/conversation.dart';
import '../platform/background_work_scheduler.dart';
import '../platform/external_url_launcher.dart';
import '../policy/mobile_error_policy.dart';
import '../platform/deep_link_bridge.dart';
import '../platform/biometric_gate.dart';
import '../policy/mobile_runtime_policy.dart';
import '../policy/pinned_ids.dart';
import '../theme/app_assets.dart';
import '../theme/app_theme.dart';
import '../widgets/we_ui.dart';

part 'mobile_startup_shell_state.part.dart';
part 'mobile_startup_shell_screens.part.dart';

const mobileBundledLegalVersion = '1';

String _requiredLegalVersion(MobileAppConfigData? config, String accepted) {
  final rawVersion = config?.raw['legal_version'];
  final version = rawVersion is String ? rawVersion.trim() : '';
  if (config?.ok == true && version.isNotEmpty) return version;
  return accepted.isEmpty ? mobileBundledLegalVersion : accepted;
}

enum MobileStartupRoute { legal, authAutoLogin, auth, onboarding, home }

@visibleForTesting
MobileStartupRoute resolveMobileStartupRoute({
  required MobileSessionData session,
  required MobileAppConfigData? appConfig,
}) {
  final accepted = session.legalAcceptedVersion.trim();
  if (accepted != _requiredLegalVersion(appConfig, accepted)) {
    return MobileStartupRoute.legal;
  }

  final loggedIn = session.hasAuth;
  final canAutoLogin = session.canAutoLogin;
  if (!loggedIn && canAutoLogin) return MobileStartupRoute.authAutoLogin;
  if (!loggedIn) return MobileStartupRoute.auth;

  final adminMode = MobileConversationRuntimePolicy.isAdminAccountKind(
    session.accountKind,
  );
  final setupComplete = adminMode ||
      session.personalPlan ||
      session.setupComplete ||
      session.fhdHost.trim().isNotEmpty;
  return setupComplete
      ? MobileStartupRoute.home
      : MobileStartupRoute.onboarding;
}

@visibleForTesting
ThemeMode mobileThemeModeFromSession(String rawMode) {
  switch (rawMode.trim().toLowerCase()) {
    case 'light':
      return ThemeMode.light;
    case 'dark':
      return ThemeMode.dark;
    default:
      return ThemeMode.dark;
  }
}

class MobileStartupApp extends StatefulWidget {
  const MobileStartupApp({
    super.key,
    required this.repository,
    this.biometricGate = const PlatformBiometricGate(),
    this.deepLinkBridge = const MobileDeepLinkBridge(),
    this.backgroundWorkScheduler = const PlatformBackgroundWorkScheduler(),
    this.openExternalUrl = launchExternalUrl,
    this.openLegalDocument = openMobileLegalDocument,
    this.enableBiometricGate = true,
  });

  final MobileRepository repository;
  final PlatformBiometricGate biometricGate;
  final MobileDeepLinkBridge deepLinkBridge;
  final PlatformBackgroundWorkScheduler backgroundWorkScheduler;
  final ExternalUrlLauncher openExternalUrl;
  final MobileLegalReader openLegalDocument;
  final bool enableBiometricGate;

  @override
  State<MobileStartupApp> createState() => _MobileStartupAppState();
}

class _MobileStartupAppState extends _MobileStartupStateBase with WidgetsBindingObserver {
  bool _checkedRemoteConfig = false;

  String get _legalVersion =>
      _requiredLegalVersion(_appConfig, _session.legalAcceptedVersion.trim());

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _sessionSubscription = _client.sessionChanges.listen(_handleSessionChanged);
    _deepLinkSubscription = widget.deepLinkBridge.routes.listen(_queueDeepLink);
    unawaited(_bootstrap());
    unawaited(_loadInitialDeepLinkRoute());
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      unawaited(_client.loadSession(forceReload: true));
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _sessionSubscription?.cancel();
    _deepLinkSubscription?.cancel();
    _homeController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return MobileRepositoryScope(
      repository: widget.repository,
      child: MaterialApp(
        debugShowCheckedModeBanner: false,
        title: 'XCAGI',
        navigatorKey: _navigatorKey,
        scaffoldMessengerKey: _scaffoldMessengerKey,
        theme: AppTheme.light(),
        darkTheme: AppTheme.dark(),
        themeMode: switch (_route) {
          null ||
          MobileStartupRoute.legal ||
          MobileStartupRoute.auth ||
          MobileStartupRoute.authAutoLogin =>
            ThemeMode.light,
          _ => mobileThemeModeFromSession(_session.themeMode),
        },
        builder: (context, child) {
          if (!_needsDeviceUnlock) return child!;
          return _BiometricLockScreen(
            checking: _biometricPromptInFlight,
            retry: () => _continueAfterDeviceUnlock(retry: true),
          );
        },
        home: _buildHome(),
      ),
    );
  }

  Widget _buildHome() {
    if (_route == null) return const _StartupLoadingScreen();

    switch (_route!) {
      case MobileStartupRoute.legal:
        return LegalConsentScreen(
          key: ValueKey(_legalVersion),
          openDocument: widget.openLegalDocument,
          onAccepted: _acceptLegalAndRefresh,
        );
      case MobileStartupRoute.authAutoLogin:
      case MobileStartupRoute.auth:
        return AuthScreen(
          repository: widget.repository,
          onDone: _refreshRouteFromSession,
          openExternalUrl: widget.openExternalUrl,
          legalConsentAlreadyRecorded: true,
        );
      case MobileStartupRoute.onboarding:
        return MobileOnboardingScreen(
          repository: widget.repository,
          onFinish: _finishOnboarding,
        );
      case MobileStartupRoute.home:
        return HomeShell(
          repository: widget.repository,
          controller: _homeController,
        );
    }
  }

  Future<void> _bootstrap() async {
    final session = await _client.loadSession();
    if (!mounted) return;
    if (session.legalAcceptedVersion.trim().isEmpty) {
      await _applyStartupSession(session);
    } else {
      await _continueAfterLegal(session);
    }
  }

  Future<void> _continueAfterLegal(MobileSessionData session) async {
    if (!_checkedRemoteConfig) {
      // Do not unlock operational screens until checking the remote version.
      setState(() => _route = null);
      try {
        _appConfig = await _client.appConfig();
      } catch (_) {
        _appConfig = null;
      }
      _checkedRemoteConfig = true;
    }
    if (mounted) await _applyStartupSession(session);
  }

  Future<void> _applyStartupSession(MobileSessionData session) async {
    setState(() {
      _session = session;
      _route = resolveMobileStartupRoute(session: session, appConfig: _appConfig);
      _autoLoginStarted = false;
    });
    if (_route == MobileStartupRoute.legal) {
      unawaited(widget.backgroundWorkScheduler.cancelIosRefresh());
      return;
    }
    await _continueAfterDeviceUnlock();
  }

  void _handleSessionChanged(MobileSessionData session) {
    if (!mounted ||
        _handlingDeepLink ||
        _route == null ||
        _route == MobileStartupRoute.legal) {
      return;
    }
    final nextRoute = resolveMobileStartupRoute(
      session: session,
      appConfig: _appConfig,
    );
    setState(() {
      _session = session;
      if (_route != nextRoute) {
        _route = nextRoute;
        _autoLoginStarted = false;
      }
    });
    if (_route == MobileStartupRoute.legal) {
      unawaited(widget.backgroundWorkScheduler.cancelIosRefresh());
      return;
    }
    unawaited(_continueAfterDeviceUnlock());
  }

  Future<void> _continueAfterDeviceUnlock({bool retry = false}) async {
    if (_needsDeviceUnlock) {
      final generation = _client.authGeneration;
      if (_biometricPromptInFlight || (!retry && _attemptedUnlockGeneration == generation)) return;
      setState(() {
        _biometricPromptInFlight = true;
        _attemptedUnlockGeneration = generation;
      });
      final available = await widget.biometricGate.canAuthenticate().catchError((_) => false);
      if (!mounted) return;
      final ok = available && generation == _client.authGeneration &&
          await widget.biometricGate.prompt().catchError((_) => false);
      if (!mounted) return;
      setState(() {
        _biometricPromptInFlight = false;
        if (ok && generation == _client.authGeneration) _unlockedGeneration = generation;
      });
      if (generation != _client.authGeneration) {
        await _continueAfterDeviceUnlock();
        return;
      }
      if (_needsDeviceUnlock) return;
    }
    unawaited(_reconcileBackgroundWork(_session));
    _startAutoLoginIfNeeded();
    _tryHandlePendingDeepLink();
  }

  Future<void> _acceptLegalAndRefresh() async {
    await _client.saveLegalAcceptedVersion(_legalVersion);
    final session = await _client.loadSession();
    if (mounted) await _continueAfterLegal(session);
  }

  Future<void> _finishOnboarding() async {
    await _client.saveSetupComplete(true);
    await _refreshRouteFromSession();
  }

  Future<void> _refreshRouteFromSession() async {
    final session = await _client.loadSession();
    if (mounted) await _applyStartupSession(session);
  }

  void _startAutoLoginIfNeeded() {
    if (_route != MobileStartupRoute.authAutoLogin || _autoLoginStarted) {
      return;
    }
    _startAutoLogin();
  }

  void _startAutoLogin() {
    if (_autoLoginStarted) return;
    _autoLoginStarted = true;
    unawaited(_tryAutoLogin());
  }

  Future<void> _tryAutoLogin() async {
    try {
      await widget.repository.login(
        username: _session.savedUsername,
        password: _session.savedPassword,
        adminMode: _session.accountKind.trim().toLowerCase() == 'admin' ||
            _session.accountKind.trim().toLowerCase() == 'admin_portal',
        rememberPass: true,
        autoLogin: true,
      );
      await _refreshRouteFromSession();
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _autoLoginStarted = false;
        _route = MobileStartupRoute.auth;
      });
      _showMobileSnack('自动登录失败，请手动登录');
    }
  }

  Future<void> _loadInitialDeepLinkRoute() async {
    final route = await widget.deepLinkBridge.initialRoute();
    if (route == null || !mounted) return;
    _queueDeepLink(route);
  }

  Future<void> _reconcileBackgroundWork(
    MobileSessionData session,
  ) async {
    await widget.backgroundWorkScheduler.reconcile(session, _client).catchError((_) {});
  }

  void _queueDeepLink(String route) {
    final normalized = route.trim();
    if (normalized.isEmpty || !mounted) return;
    _pendingDeepLinkRoute = normalized;
    _tryHandlePendingDeepLink();
  }

  bool _canHandleStartupPairingDeepLink() {
    return switch (_route) {
      MobileStartupRoute.auth || MobileStartupRoute.onboarding => true,
      _ => false,
    };
  }

  void _tryHandlePendingDeepLink() {
    if (_needsDeviceUnlock || _handlingDeepLink || _pendingDeepLinkRoute == null || !mounted) {
      return;
    }
    final route = _pendingDeepLinkRoute!;
    final pairingPayload = pairingPayloadFromDeepLinkRoute(route);
    if (pairingPayload != null &&
        !_session.setupComplete &&
        _canHandleStartupPairingDeepLink()) {
      _handlingDeepLink = true;
      _pendingDeepLinkRoute = null;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) {
          _handlingDeepLink = false;
          _pendingDeepLinkRoute = route;
          return;
        }
        unawaited(_completePairingDeepLink(pairingPayload));
      });
      return;
    }
    final canRegister = resolveMobileDeepLinkDestination(route).target ==
            MobileDeepLinkTarget.register &&
        _route != null &&
        _route != MobileStartupRoute.legal;
    if (!canRegister &&
        (!_session.hasAuth || _route != MobileStartupRoute.home)) {
      return;
    }
    _pendingDeepLinkRoute = null;
    _handlingDeepLink = true;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) {
        _handlingDeepLink = false;
        return;
      }
      final handled = !_needsDeviceUnlock && _openMobileDeepLink(route);
      if (!handled) _pendingDeepLinkRoute = route;
      _handlingDeepLink = false;
      _tryHandlePendingDeepLink();
    });
  }

  Future<void> _completePairingDeepLink(String payload) async {
    try {
      await widget.repository.exchangePairingCode(payload);
      if (!mounted) return;
      await _refreshRouteFromSession();
      if (!mounted) return;
      _showMobileSnackAfterFrame('设备绑定成功');
    } catch (error) {
      if (!mounted) return;
      _showMobileSnackAfterFrame(
        mobileProductErrorMessage(
          error is MobileRepositoryException
              ? error.message
              : mobileErrorText(error),
          '设备配对失败，请刷新二维码或输入设备码',
        ),
      );
    } finally {
      _handlingDeepLink = false;
      _tryHandlePendingDeepLink();
    }
  }

  void _showMobileSnackAfterFrame(String message) {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      _showMobileSnack(message);
    });
  }
}
