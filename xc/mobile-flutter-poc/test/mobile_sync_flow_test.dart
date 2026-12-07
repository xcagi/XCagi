import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_models.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_session_store.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_sync_flow.dart';
import 'package:xcagi_flutter_poc/src/features/profile/profile_screen.dart';
import 'package:xcagi_flutter_poc/src/theme/app_theme.dart';

MobileEnvelope<Map<String, Object?>> _ok(Map<String, Object?> data) =>
    MobileEnvelope<Map<String, Object?>>(
      success: true,
      message: 'success',
      data: data,
      raw: const {'success': true},
    );

class _FakeSyncApi extends MobileApiClient {
  _FakeSyncApi({
    this.failStep = '',
    this.conflicts = const [],
    this.conflictTotal,
    this.truncated,
    this.statusCount,
    this.changes = const [],
    this.cursor = 0,
    this.acked,
    this.accountCursor = false,
    this.switchAt = '',
    int startCursor = 0,
  }) : session = MobileSessionData(syncCursor: startCursor);

  final String failStep;
  final List<Map<String, Object?>> conflicts;
  int? conflictTotal;
  bool? truncated;
  final int? statusCount;
  final List<Map<String, Object?>> changes;
  final int cursor;
  final int? acked;
  final bool accountCursor;
  final String switchAt;
  MobileSessionData session;
  final calls = <String>[];
  int? pulledSince;
  List<Map<String, Object?>>? pushedItems;

  void _maybeFail(String step) {
    if (switchAt == step) {
      beginLoginAttempt();
      session = const MobileSessionData(syncCursor: 0);
    }
    if (failStep == step) {
      throw const MobileApiException(
        statusCode: 500,
        message: '同步服务暂不可用',
        body: <String, Object?>{},
      );
    }
  }

  @override
  Future<MobileSessionData> loadSession({bool forceReload = false}) async =>
      session;

  @override
  Future<void> saveSyncState({
    int? syncCursor,
    int? expectedCursor,
    String? lastSyncAt,
    bool? autoSync,
    int? authGeneration,
  }) async {
    calls.add('save');
    _maybeFail('save');
    session = session.copyWith(
      syncCursor: syncCursor ?? session.syncCursor,
      lastSyncAt: lastSyncAt ?? session.lastSyncAt,
    );
  }

  @override
  Future<MobileEnvelope<Map<String, Object?>>> syncStatus() async {
    calls.add('status');
    _maybeFail('status');
    return _ok({'healthy': true, 'conflict_count': statusCount ?? conflicts.length});
  }

  @override
  Future<MobileEnvelope<Map<String, Object?>>> syncPush(
    List<Map<String, Object?>> items,
  ) async {
    calls.add('push');
    pushedItems = items;
    _maybeFail('push');
    return _ok({'written': items.length, 'apply': const {}});
  }

  @override
  Future<MobileEnvelope<Map<String, Object?>>> syncPull({
    int sinceCursor = 0,
  }) async {
    calls.add('pull');
    pulledSince = sinceCursor;
    _maybeFail('pull');
    return _ok({'cursor': cursor, 'changes': changes, if (accountCursor) 'cursor_scope': 'account'});
  }

  @override
  Future<MobileEnvelope<Map<String, Object?>>> syncAck(int cursor) async {
    calls.add('ack');
    expect(session.syncCursor, cursor);
    _maybeFail('ack');
    return _ok({'acked': acked ?? cursor});
  }

  @override
  Future<MobileEnvelope<Map<String, Object?>>> syncConflicts() async {
    calls.add('conflicts');
    _maybeFail('conflicts');
    return _ok({
      'items': conflicts,
      if (conflictTotal != null) 'total': conflictTotal,
      if (truncated != null) 'truncated': truncated,
    });
  }

  // 个人页其余加载项离线失败即可（页面会吞掉错误）。
  @override
  Future<MobileEnvelope<WalletBalanceData>> walletBalance() => throw 'offline';

  @override
  Future<MobileEnvelope<Map<String, Object?>>> me() => throw 'offline';

  @override
  Future<MobileAppConfigData> appConfig({
    int currentVersionCode = 0,
    String sku = '',
  }) =>
      throw 'offline';
}

class _ProfileSyncApi extends _FakeSyncApi {
  _ProfileSyncApi({int? confirmed})
      : super(
          cursor: 7,
          acked: confirmed,
          accountCursor: true,
          changes: const [{'id': 7}],
          conflicts: const [{'entity_type': '订单', 'entity_id': 7}],
        );

  final _sessions = StreamController<MobileSessionData>.broadcast();

  @override
  Stream<MobileSessionData> get sessionChanges => _sessions.stream;

  void emitCurrentSession() => _sessions.add(session);

  void switchAccount() {
    beginLoginAttempt();
    session = MobileSessionData.empty;
    _sessions.add(session);
  }

  @override
  void dispose() {
    unawaited(_sessions.close());
    super.dispose();
  }

  @override
  Future<MobileAppConfigData> appConfig({
    int currentVersionCode = 0,
    String sku = '',
  }) async =>
      const MobileAppConfigData(
        ok: true,
        legalVersion: '1',
        raw: {},
        profilePage: MobileProfilePageConfig(
          enabled: true,
          revision: 'test',
          heroVariant: '',
          headline: '',
          subtitle: '',
          statusReady: '资料、头像和工作台状态已同步',
          statusSyncing: '',
          primaryChip: '',
          secondaryChip: '',
          accent: '',
        ),
      );
}

void main() {
  test('an older receipt cannot overwrite a concurrently persisted device page', () async {
    final store = MemoryMobileSessionStore(const MobileSessionData(syncCursor: 3));
    final api = MobileApiClient(sessionStore: store);
    addTearDown(api.dispose);
    await api.loadSession();
    await store.save(const MobileSessionData(syncCursor: 9));
    await expectLater(
      api.saveSyncState(syncCursor: 5, expectedCursor: 3),
      throwsStateError,
    );
    expect((await store.load()).syncCursor, 9);
  });

  test('resuming after a native route change fences the previous backend', () async {
    const lan = MobileSessionData(accessToken: 'a', serverMode: 'lan', fhdHost: 'desk', syncCursor: 8);
    final store = MemoryMobileSessionStore(lan);
    final api = MobileApiClient(sessionStore: store);
    addTearDown(api.dispose);
    await api.loadSession();
    final generation = api.authGeneration;
    await store.save(lan.copyWith(serverMode: 'cloud', syncCursor: 0));
    final resumed = await api.loadSession(forceReload: true);
    expect(resumed.serverMode, 'cloud');
    expect(resumed.syncCursor, 0);
    expect(api.authGeneration, greaterThan(generation));
    await api.saveSyncState(syncCursor: 19, authGeneration: generation);
    expect((await store.load()).syncCursor, 0);
  });

  for (final step in ['status', 'push', 'pull', 'conflicts']) {
    test('account switch during $step stops the original sync', () async {
      final api = _FakeSyncApi(startCursor: 31, cursor: 99, switchAt: step);
      await expectLater(runMobileSync(api), throwsA(contains('同步上下文已变更')));
      final sequence = ['status', 'push', 'pull', 'conflicts'];
      expect(api.calls, sequence.take(sequence.indexOf(step) + 1).toList());
      expect(api.session.syncCursor, 0);
      expect(api.session.lastSyncAt, isEmpty);
    });
  }

  test('runs status → push → pull → conflicts and advances cursor', () async {
    final api = _FakeSyncApi(startCursor: 3, cursor: 9, changes: const [
      {'id': 4},
      {'id': 5},
    ], conflicts: const [
      {'entity_type': 'customer', 'entity_id': '42'},
    ]);
    final result = await runMobileSync(api);
    expect(api.calls, ['status', 'push', 'pull', 'conflicts', 'save']);
    expect(api.pulledSince, 3);
    expect(api.pushedItems, isEmpty);
    expect(result.summary, '已同步：推送 0 条，拉取 2 条变更，1 条冲突待处理');
    expect(api.session.syncCursor, 9);
    expect(api.session.lastSyncAt, isNotEmpty);
    // 游标只进不退。
    final again = _FakeSyncApi(startCursor: 7);
    await runMobileSync(again);
    expect(again.session.syncCursor, 7);
  });

  test('adopts the first scoped page when upgrading a stored node cursor', () async {
    final api = _FakeSyncApi(startCursor: 900, cursor: 12, accountCursor: true);
    await runMobileSync(api);
    expect(api.pulledSince, 900);
    expect(api.session.syncCursor, 12);
  });

  test('host receipt from another device never skips local changes', () async {
    final api = _FakeSyncApi(cursor: 9, acked: 55, accountCursor: true);
    await runMobileSync(api);
    expect(api.calls, ['status', 'push', 'pull', 'conflicts', 'save', 'ack', 'save']);
    expect(api.session.syncCursor, 9);
    expect(api.session.lastSyncAt, isNotEmpty);
  });

  test('retries an interrupted receipt from the saved page', () async {
    final offline = _FakeSyncApi(cursor: 9, accountCursor: true, failStep: 'ack');
    await expectLater(runMobileSync(offline), throwsA(contains('确认同步进度失败')));
    expect(offline.session.syncCursor, 9);
    expect(offline.session.lastSyncAt, isEmpty);
    final reconnect = _FakeSyncApi(cursor: 9, accountCursor: true)
      ..session = offline.session;
    await runMobileSync(reconnect);
    expect(reconnect.pulledSince, 9);
    expect(reconnect.calls, contains('ack'));
    expect(reconnect.session.lastSyncAt, isNotEmpty);
  });

  test('a failed cursor write is never acknowledged', () async {
    final api = _FakeSyncApi(cursor: 9, accountCursor: true, failStep: 'save');
    await expectLater(runMobileSync(api), throwsA(isA<MobileApiException>()));
    expect(api.calls, isNot(contains('ack')));
    expect(api.session.syncCursor, 0);
  });

  test('a short or stale host receipt cannot complete sync', () async {
    final api = _FakeSyncApi(cursor: 9, acked: 8, accountCursor: true);
    await expectLater(runMobileSync(api), throwsA(contains('宿主尚未确认本页')));
    expect(api.session.lastSyncAt, isEmpty);
  });

  test('account change during receipt never marks the new session synced', () async {
    final api = _FakeSyncApi(cursor: 9, accountCursor: true, switchAt: 'ack');
    await expectLater(runMobileSync(api), throwsA(contains('同步上下文已变更')));
    expect(api.session.syncCursor, 0);
    expect(api.session.lastSyncAt, isEmpty);
  });

  test('push failure stops the flow and keeps the cursor', () async {
    final api = _FakeSyncApi(failStep: 'push', startCursor: 2, cursor: 9);
    await expectLater(runMobileSync(api), throwsA('推送本地变更失败：同步服务暂不可用'));
    expect(api.calls, ['status', 'push']);
    expect(api.session.syncCursor, 2);
  });

  testWidgets('profile 同步 button runs sync and shows result and conflicts',
      (tester) async {
    tester.view.physicalSize = const Size(430, 1800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final api = _FakeSyncApi(conflicts: const [
      {'entity_type': 'order', 'entity_id': '7', 'conflict_note': '云端较新'},
    ]);
    await tester.pumpWidget(MaterialApp(
      theme: AppTheme.light(),
      home: Scaffold(body: ProfileScreen(api: api)),
    ));
    await tester.pumpAndSettle();
    expect(api.calls, isEmpty, reason: '打开页面不应自动同步');

    await tester.tap(find.text('同步'));
    await tester.pumpAndSettle();
    expect(find.text('已同步：推送 0 条，拉取 0 条变更，1 条冲突待处理'), findsOneWidget);
    expect(find.text('同步冲突 1 条'), findsOneWidget);
    expect(find.text('order #7 云端较新'), findsOneWidget);
  });

  for (final total in [0, 49, 50, 51, 80]) {
    test('same-response conflict total $total controls the summary', () async {
      final count = total > 50 ? 50 : total;
      final api = _FakeSyncApi(
        conflicts: List.generate(count, (i) => {'entity_id': i + 1}),
        conflictTotal: total,
        truncated: total > count,
        statusCount: 999,
      );
      final result = await runMobileSync(api);
      expect(result.conflicts, hasLength(count));
      expect(result.conflictCountText, '$total');
      expect(result.summary, contains(total == 0 ? '无冲突' : '$total 条冲突待处理'));
      expect(result.previewNote, total > count ? '仅预览前 50 条' : '');
      expect(result.summary, isNot(contains('999')));
    });
  }

  for (final count in [49, 50]) {
    test('legacy list of $count conflicts uses a lower bound only at the cap', () async {
      final result = await runMobileSync(_FakeSyncApi(
        conflicts: List.generate(count, (i) => {'entity_id': i + 1}),
        statusCount: 80,
      ));
      expect(result.conflictCountText, count == 50 ? '至少 50' : '49');
      expect(result.truncated, count == 50);
      expect(result.summary, isNot(contains('80')));
    });
  }

  testWidgets('profile shows the same total and all preview rows and replaces them on refresh',
      (tester) async {
    tester.view.physicalSize = const Size(430, 1800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final rows = List<Map<String, Object?>>.generate(
      50, (i) => {'entity_type': 'order', 'entity_id': i + 1},
    );
    final api = _FakeSyncApi(conflicts: rows, conflictTotal: 80, truncated: true, statusCount: 7);
    await tester.pumpWidget(MaterialApp(
      theme: AppTheme.light(),
      home: Scaffold(body: ProfileScreen(api: api)),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.text('同步'));
    await tester.pumpAndSettle();
    expect(find.text('同步冲突 80 条'), findsOneWidget);
    expect(find.textContaining('80 条冲突待处理（仅预览前 50 条）'), findsOneWidget);
    final preview = tester.widget<Text>(find.textContaining('order #50'));
    expect(preview.data!.split('\n'), hasLength(51));
    expect(preview.data!.startsWith('仅预览前 50 条\n'), isTrue);
    expect(preview.maxLines, isNull);

    api.conflictTotal = null;
    api.truncated = null;
    await tester.tap(find.text('同步'));
    await tester.pumpAndSettle();
    expect(find.text('同步冲突 至少 50 条'), findsOneWidget);
    expect(find.textContaining('至少 50 条冲突待处理'), findsOneWidget);

    rows.clear();
    api.conflictTotal = 0;
    api.truncated = false;
    await tester.tap(find.text('同步'));
    await tester.pumpAndSettle();
    expect(find.textContaining('无冲突'), findsOneWidget);
    expect(find.textContaining('order #50'), findsNothing);
    expect(find.text('同步冲突 至少 50 条'), findsNothing);
  });

  testWidgets('profile 同步 button reports failure', (tester) async {
    final api = _FakeSyncApi(failStep: 'pull');
    await tester.pumpWidget(MaterialApp(
      theme: AppTheme.light(),
      home: Scaffold(body: ProfileScreen(api: api)),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.text('同步'));
    await tester.pumpAndSettle();
    expect(find.text('同步失败，点「同步」重试'), findsOneWidget);
    expect(find.text('拉取同步变更失败：同步服务暂不可用'), findsOneWidget);
  });

  testWidgets('Android keeps same-account receipts and clears them after switching', (tester) async {
    final api = _ProfileSyncApi(confirmed: 7);
    addTearDown(api.dispose);
    await tester.pumpWidget(MaterialApp(
      theme: AppTheme.light().copyWith(platform: TargetPlatform.android),
      home: Scaffold(body: ProfileScreen(api: api)),
    ));
    await tester.pumpAndSettle();
    expect(find.text('资料、头像和工作台状态已同步'), findsNothing);
    expect(find.text('点「同步」核对数据'), findsOneWidget);
    await tester.tap(find.text('同步'));
    await tester.pumpAndSettle();
    api.emitCurrentSession();
    await tester.pumpAndSettle();
    expect(find.textContaining('已同步：推送 0 条，拉取 1 条'), findsOneWidget);
    expect(find.text('同步冲突 1 条'), findsOneWidget);
    api.switchAccount();
    await tester.pumpAndSettle();
    expect(find.textContaining('已同步：推送'), findsNothing);
    expect(find.text('同步冲突 1 条'), findsNothing);
    expect(find.text('资料、头像和工作台状态已同步'), findsNothing);
    expect(find.text('点「同步」核对数据'), findsOneWidget);
  });

  for (final confirmed in [6, 7]) {
    testWidgets('iOS foreground sync displays only the host receipt (ack $confirmed)', (tester) async {
      final api = _ProfileSyncApi(confirmed: confirmed);
      addTearDown(api.dispose);
      await tester.pumpWidget(MaterialApp(
        theme: AppTheme.light().copyWith(platform: TargetPlatform.iOS),
        home: Scaffold(body: ProfileScreen(api: api)),
      ));
      await tester.pumpAndSettle();
      expect(find.text('资料、头像和工作台状态已同步'), findsNothing);
      expect(find.text('在前台点「同步」核对数据'), findsOneWidget);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();
      expect(api.calls, isEmpty);
      await tester.tap(find.text('同步'));
      await tester.pumpAndSettle();
      expect(api.calls, contains('ack'));
      if (confirmed == 7) {
        expect(find.textContaining('已同步：推送 0 条，拉取 1 条'), findsOneWidget);
        api.switchAccount();
        await tester.pumpAndSettle();
        expect(find.text('在前台点「同步」核对数据'), findsOneWidget);
        expect(find.textContaining('已同步：'), findsNothing);
      } else {
        expect(find.text('同步失败，点「同步」重试'), findsOneWidget);
        expect(find.textContaining('已同步：'), findsNothing);
      }
    });
  }
}
