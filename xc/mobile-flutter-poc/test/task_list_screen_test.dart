import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_models.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_session_store.dart';
import 'package:xcagi_flutter_poc/src/features/tasks/native_task_workspace_screen.dart';
import 'package:xcagi_flutter_poc/src/features/approval/approval_screens.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_repository.dart';
import 'package:xcagi_flutter_poc/src/features/tasks/task_list_screen.dart';
import 'package:xcagi_flutter_poc/src/widgets/we_ui.dart';

MobileTaskSummary task({
  String id = 'task/a',
  String conversation = 'chat?b',
}) =>
    MobileTaskSummary.fromJson({
      'task_id': id,
      'title': '整理考勤',
      'conversation_id': conversation,
      'status': 'completed',
      'attention_state': 'result_unread',
    });

class TaskApi extends MobileApiClient {
  TaskApi()
      : super(sessionStore: MemoryMobileSessionStore(MobileSessionData.empty));
  final requested = <String>[];
  bool denied = false;
  bool offline = false;
  String status = 'completed';
  Map<String, Object?> phaseFacts = {};
  Completer<void>? delayedRead;
  @override
  Future<Map<String, Object?>> workspaceRequest(
    String path, {
    String method = 'GET',
    Map<String, String> query = const {},
    Map<String, Object?>? body,
    required int expectedGeneration,
    required String expectedBase,
    String activeModId = '',
  }) async {
    requested.add(path);
    if (offline) throw TimeoutException('network timeout');
    if (denied) {
      throw const MobileApiException(
          statusCode: 403, message: '没有权限', body: {});
    }
    final responseStatus = status;
    final gate = delayedRead;
    delayedRead = null;
    if (gate != null) await gate.future;
    return {
      'success': true,
      'data': {
        'task_id': 'task/a',
        'title': '整理考勤',
        'status': responseStatus,
        ...phaseFacts,
        'capabilities': <String, bool>{'pause': responseStatus == 'running'}
      }
    };
  }
}

class Tasks extends MobileRepository {
  Tasks(this.api) : super(client: api);
  final TaskApi api;
  Future<List<MobileTaskSummary>> Function() load = () async => [];
  int loads = 0;
  Future<List<MobileDesktopDevice>> Function() loadDevices = () async => [];
  @override
  Future<List<MobileTaskSummary>> loadTasks({int limit = 50}) {
    loads++;
    return load();
  }

  @override
  Future<MobileDesktopDeviceListData> loadDesktopPresence() async {
    final items = await loadDevices();
    return MobileDesktopDeviceListData(
      items: items,
      onlineCount: items.where((item) => item.online).length,
      activeWebSessionCount: activeWebSessions,
    );
  }

  int activeWebSessions = 0;

  @override
  Future<List<ApprovalRequest>> loadApprovals() async => [];
}

void main() {
  test('workspace route preserves task and conversation identities', () {
    final uri = Uri.parse(task().workspacePath);
    expect(uri.pathSegments, ['workspaces', 'task/a']);
    expect(uri.queryParameters['conversation'], 'chat?b');
    expect(
      Uri.parse(
        task(conversation: '').workspacePath,
      ).queryParameters['conversation'],
      'task/a',
    );
    expect(
      XcagiMobileEndpoints.taskDetail('task/a?b'),
      'api/mobile/v1/tasks/task%2Fa%3Fb',
    );
  });

  testWidgets('loading, error retry, and empty states remain visible', (
    tester,
  ) async {
    final pending = Completer<List<MobileTaskSummary>>();
    final repo = Tasks(TaskApi())..load = () => pending.future;
    addTearDown(() async {
      await repo.dispose();
      repo.api.dispose();
    });
    await tester.pumpWidget(
      MaterialApp(home: TaskListScreen(repository: repo)),
    );
    expect(find.byType(CircularProgressIndicator), findsOneWidget);
    await tester.pump();
    expect(repo.loads, 1);
    pending.completeError(const MobileRepositoryException('任务列表加载失败'));
    await tester.pumpAndSettle();
    expect(find.text('下拉刷新，或点击重试'), findsOneWidget);
    expect(find.text('暂无任务'), findsNothing);
    repo.load = () async => [];
    await tester.tap(find.byIcon(Icons.refresh));
    await tester.pumpAndSettle();
    expect(repo.loads, 2);
    expect(find.text('暂无任务'), findsOneWidget);
    expect(find.byType(RefreshIndicator), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('task rows and approval count preserve the host evidence', (tester) async {
    final api = TaskApi();
    final repo = Tasks(api)..load = () async => [
      for (final fields in <Map<String, Object?>>[
        {'task_id': 'generic'},
        {'task_id': 'input', 'attention_state': 'input_required', 'execution_target': 'cloud'},
        {'task_id': 'approval', 'approval_status': 'pending', 'execution_target': 'desktop:mac-1'},
        {'task_id': 'uncertain', 'outcome_uncertain': true, 'approval_required': true},
      ]) MobileTaskSummary.fromJson({'status': 'waiting_user', ...fields}),
    ];
    addTearDown(() async {
      await repo.dispose();
      api.dispose();
    });
    await tester.pumpWidget(MaterialApp(home: TaskListScreen(repository: repo)));
    await tester.pumpAndSettle();
    expect(find.text('1 项任务需要你确认'), findsOneWidget);
    for (final row in [
      ('generic', '等待处理', '执行端未知'), ('input', '等待补充信息', '云端'),
      ('approval', '待审批', '桌面端'), ('uncertain', '结果待核对', '执行端未知'),
    ]) {
      final cell = find.byKey(ValueKey<String>(row.$1));
      expect(find.descendant(of: cell, matching: find.text(row.$2)), findsOneWidget);
      expect(find.descendant(of: cell, matching: find.text(row.$3)), findsOneWidget);
    }
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('native task list and detail show verification and delivery independently', (tester) async {
    final api = TaskApi()..phaseFacts = {
      'execution_status': 'completed',
      'approval_status': 'not_required',
      'verification_status': 'failed',
      'delivery_status': 'withheld',
    };
    final repo = Tasks(api)..load = () async => [
      MobileTaskSummary.fromJson({
        'task_id': 'task/a', 'title': '整理考勤', 'status': 'completed',
        'attention_state': 'result_unread', ...api.phaseFacts,
      }),
    ];
    addTearDown(() async {
      await repo.dispose();
      api.dispose();
    });
    await tester.pumpWidget(MaterialApp(home: TaskListScreen(repository: repo)));
    await tester.pumpAndSettle();
    expect(find.text('核验未通过'), findsOneWidget);
    expect(find.text('有结果待查看'), findsNothing);
    await tester.tap(find.text('整理考勤'));
    await tester.pumpAndSettle();
    expect(find.text('状态：核验未通过'), findsOneWidget);
    api.phaseFacts = {
      ...api.phaseFacts, 'verification_status': 'passed', 'delivery_status': 'ready',
    };
    await tester.tap(find.byTooltip('刷新任务'));
    await tester.pumpAndSettle();
    expect(find.text('状态：等待交付'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
  });

  for (final count in [1000, 10000]) {
    testWidgets('task list lazily mounts rows for $count tasks', (tester) async {
      final api = TaskApi();
      final repo = Tasks(api)
        ..load = () async => List.generate(
              count,
              (index) => MobileTaskSummary.fromJson({
                'task_id': 'stress-$index',
                'title': '压力任务 $index',
                'status': 'completed',
              }),
            );
      addTearDown(() async {
        await repo.dispose();
        api.dispose();
      });

      await tester.pumpWidget(
        MaterialApp(home: TaskListScreen(repository: repo)),
      );
      await tester.pumpAndSettle();
      final rows = find.byType(WeCell, skipOffstage: false);
      expect(find.byKey(const ValueKey<String>('stress-0')), findsOneWidget);
      expect(find.text('压力任务 ${count - 1}'), findsNothing);
      expect(rows.evaluate().length, greaterThan(0));
      expect(rows.evaluate().length, lessThan(100));

      await tester.drag(
        find.byType(CustomScrollView),
        const Offset(0, -500),
      );
      await tester.pumpAndSettle();
      final position =
          tester.state<ScrollableState>(find.byType(Scrollable)).position;
      final offset = position.pixels;
      expect(offset, greaterThan(0));
      expect(rows.evaluate().length, lessThan(100));

      // A polling refresh with new model instances but the same task IDs
      // must keep the viewport instead of recreating the whole list.
      await tester.pump(const Duration(seconds: 15));
      await tester.pumpAndSettle();
      expect(repo.loads, 2);
      expect(position.pixels, closeTo(offset, 1));
      expect(rows.evaluate().length, lessThan(100));
      await tester.pumpWidget(const SizedBox());
    });
  }

  testWidgets('task list recovers by read-only polling after timeout', (
    tester,
  ) async {
    final api = TaskApi();
    final repo = Tasks(api)..load = () async => [task()];
    addTearDown(() async {
      await repo.dispose();
      api.dispose();
    });
    await tester.pumpWidget(MaterialApp(home: TaskListScreen(repository: repo)));
    await tester.pumpAndSettle();
    expect(repo.loads, 1);
    expect(find.text('整理考勤'), findsOneWidget);

    repo.load = () async => throw TimeoutException('network timeout');
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(repo.loads, 2);
    expect(find.text('整理考勤'), findsNothing);
    expect(find.text('暂无任务'), findsNothing);

    // First failure waits five seconds, without another parallel request.
    await tester.pump(const Duration(seconds: 4));
    expect(repo.loads, 2);
    repo.load = () async => [task()];
    await tester.pump(const Duration(seconds: 1));
    await tester.pumpAndSettle();
    expect(repo.loads, 3);
    expect(find.text('整理考勤'), findsOneWidget);
    expect(api.requested, isEmpty);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    await tester.pump(const Duration(seconds: 60));
    expect(repo.loads, 3);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();
    expect(repo.loads, 4);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('poll restarts when the app resumes over a covered task route',
      (tester) async {
    final api = TaskApi();
    final repo = Tasks(api)..load = () async => [task()];
    addTearDown(() async {
      await repo.dispose();
      api.dispose();
    });
    await tester.pumpWidget(MaterialApp(home: TaskListScreen(repository: repo)));
    await tester.pumpAndSettle();
    final navigator = Navigator.of(tester.element(find.byType(TaskListScreen)));
    unawaited(navigator.push<void>(
      MaterialPageRoute(builder: (_) => const Scaffold(body: Text('其他页面'))),
    ));
    await tester.pumpAndSettle();
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    await tester.pump(const Duration(seconds: 60));
    expect(repo.loads, 1);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();
    expect(repo.loads, 1);
    navigator.pop();
    await tester.pumpAndSettle();
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(repo.loads, 2);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('returning from approvals immediately reads the original tasks',
      (tester) async {
    final api = TaskApi();
    final repo = Tasks(api)..load = () async => [
      MobileTaskSummary.fromJson({
        'task_id': 'task/a',
        'title': '整理考勤',
        'status': 'waiting_user',
        'approval_status': 'pending',
      }),
    ];
    addTearDown(() async {
      await repo.dispose();
      api.dispose();
    });
    await tester.pumpWidget(MaterialApp(home: TaskListScreen(repository: repo)));
    await tester.pumpAndSettle();
    await tester.tap(find.text('1 项任务需要你确认'));
    await tester.pumpAndSettle();
    expect(find.byType(ApprovalListScreen), findsOneWidget);
    repo.load = () async => [task()];
    Navigator.of(tester.element(find.byType(ApprovalListScreen))).pop();
    await tester.pumpAndSettle();
    expect(repo.loads, 2);
    expect(find.text('1 项任务需要你确认'), findsNothing);
    expect(find.text('有结果待查看'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('resume during an existing list read reconciles once more',
      (tester) async {
    final api = TaskApi();
    final gate = Completer<List<MobileTaskSummary>>();
    final repo = Tasks(api)..load = () => gate.future;
    addTearDown(() async {
      await repo.dispose();
      api.dispose();
    });
    await tester.pumpWidget(MaterialApp(home: TaskListScreen(repository: repo)));
    await tester.pump();
    expect(repo.loads, 1);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    repo.load = () async => [];
    gate.complete([task()]);
    await tester.pumpAndSettle();
    expect(repo.loads, 2);
    expect(find.text('整理考勤'), findsNothing);
    expect(find.text('暂无任务'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('device read failures are unknown, then recover by polling',
      (tester) async {
    final api = TaskApi();
    final repo = Tasks(api);
    repo.load = () async => [task()];
    repo.loadDevices = () async => [
      const MobileDesktopDevice(
        deviceId: 'desktop-1',
        label: 'Mac',
        platform: 'macos',
        online: true,
        lastSeenAt: '',
      ),
    ];
    addTearDown(() async {
      await repo.dispose();
      api.dispose();
    });
    await tester.pumpWidget(MaterialApp(home: TaskListScreen(repository: repo)));
    await tester.pumpAndSettle();
    expect(find.text('桌面在线：Mac'), findsOneWidget);
    repo.activeWebSessions = 1;
    repo.loadDevices = () async => [];
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(find.text('暂无桌面设备记录\n网页会话活跃：1'), findsOneWidget);
    expect(find.textContaining('桌面在线'), findsNothing);
    repo.activeWebSessions = 0;
    repo.loadDevices = () async => throw TimeoutException('network timeout');
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(find.text('桌面在线：Mac'), findsNothing);
    expect(find.text('桌面连接状态未知，请刷新'), findsOneWidget);
    expect(find.text('整理考勤'), findsOneWidget);
    repo.loadDevices = () async => [];
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();
    expect(find.text('暂无桌面设备记录'), findsOneWidget);
    expect(repo.loads, 4);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('workspace reconciles original task and hides revoked snapshot', (
    tester,
  ) async {
    final api = TaskApi()..status = 'running';
    final repo = Tasks(api);
    addTearDown(() async {
      await repo.dispose();
      api.dispose();
    });
    await tester.pumpWidget(MaterialApp(
      home: NativeTaskWorkspaceScreen(taskId: 'task/a', repository: repo),
    ));
    await tester.pumpAndSettle();
    expect(find.text('状态：正在处理'), findsOneWidget);
    expect(api.requested.length, 1);

    api.offline = true;
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(find.text('状态待同步，暂不可执行任务操作'), findsOneWidget);
    final pause = tester.widget<OutlinedButton>(
      find.widgetWithText(OutlinedButton, '暂停'),
    );
    expect(pause.onPressed, isNull);
    expect(api.requested.length, 2);

    api.offline = false;
    api.status = 'completed';
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();
    expect(find.text('状态：已完成'), findsOneWidget);
    expect(find.text('状态待同步，暂不可执行任务操作'), findsNothing);
    expect(api.requested.length, 3);

    api.denied = true;
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(find.text('整理考勤'), findsNothing);
    expect(find.textContaining('权限'), findsOneWidget);
    expect(api.requested.length, 4);
    expect(
      api.requested.toSet(),
      {'api/mobile/v1/workspace/agent/tasks/task%2Fa'},
    );
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('resume discards pre-suspension response and reconciles immediately',
      (tester) async {
    final api = TaskApi()..status = 'running';
    final repo = Tasks(api);
    addTearDown(() async {
      await repo.dispose();
      api.dispose();
    });
    await tester.pumpWidget(MaterialApp(
      home: NativeTaskWorkspaceScreen(taskId: 'task/a', repository: repo),
    ));
    await tester.pumpAndSettle();
    expect(api.requested.length, 1);
    expect(find.text('状态：正在处理'), findsOneWidget);

    final gate = Completer<void>();
    api.delayedRead = gate;
    await tester.pump(const Duration(seconds: 15));
    await tester.pump();
    expect(api.requested.length, 2);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    await tester.pump();
    expect(find.text('状态待同步，暂不可执行任务操作'), findsOneWidget);

    api.status = 'completed';
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    gate.complete();
    await tester.pumpAndSettle();

    expect(api.requested.length, 3);
    expect(find.text('状态：已完成'), findsOneWidget);
    expect(find.text('状态：正在处理'), findsNothing);
    expect(find.text('状态待同步，暂不可执行任务操作'), findsNothing);
    expect(api.requested.toSet(), {
      'api/mobile/v1/workspace/agent/tasks/task%2Fa',
    });
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets(
      'task opens native result and denied result cannot expose actions',
      (tester) async {
    final api = TaskApi();
    final repo = Tasks(api)..load = () async => [task()];
    addTearDown(() async {
      await repo.dispose();
      api.dispose();
    });
    await tester
        .pumpWidget(MaterialApp(home: TaskListScreen(repository: repo)));
    await tester.pumpAndSettle();
    await tester.tap(find.bySemanticsIdentifier('xc_task_task/a'));
    await tester.pumpAndSettle();
    expect(find.byType(NativeTaskWorkspaceScreen), findsOneWidget);
    expect(
        api.requested.single, 'api/mobile/v1/workspace/agent/tasks/task%2Fa');
    Navigator.of(tester.element(find.byType(NativeTaskWorkspaceScreen))).pop();
    await tester.pumpAndSettle();
    api.denied = true;
    await tester.tap(find.text('整理考勤'));
    await tester.pumpAndSettle();
    expect(find.textContaining('权限'), findsOneWidget);
    expect(find.text('审批并执行'), findsNothing);
    api.denied = false;
    await tester.tap(find.byTooltip('刷新任务'));
    await tester.pumpAndSettle();
    expect(api.requested.length, 3);
    expect(find.text('状态：已完成'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
  });
}
