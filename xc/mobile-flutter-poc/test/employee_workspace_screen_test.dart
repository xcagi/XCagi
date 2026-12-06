import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_models.dart';
import 'package:xcagi_flutter_poc/src/features/workspace/employee_workspace_screen.dart';
import 'package:xcagi_flutter_poc/src/features/webview/desktop_tool_webview_screen.dart';

import 'employee_workspace_fixture.dart';

Future<void> show(WidgetTester tester, Api api, {List<MobileTaskSummary> tasks = const []}) async {
  tester.view.physicalSize = const Size(430, 1400);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  final repository = Repository(api, tasks: tasks);
  addTearDown(repository.dispose);
  addTearDown(api.dispose);
  await tester.pumpWidget(
      MaterialApp(home: EmployeeWorkspaceScreen(repository: repository)));
  await tester.pumpAndSettle();
}

void main() {
  test('employee task identity and step status use explicit assignment data', () {
    final task = MobileTaskSummary.fromJson({
      'task_id': 't-1', 'status': 'running', 'employee_ids': ['employee-one', 'employee-two'],
      'employee_assignments': [{'employee_id': 'employee-one', 'status': 'completed'}, {'employee_id': 'employee-two', 'status': 'running'}],
    });
    expect(task.employeeIds, ['employee-one', 'employee-two']);
    expect(task.employeeStatus('employee-one'), 'completed');
    expect(task.employeeStatus('employee-two'), 'running');
    final uncertain = MobileTaskSummary.fromJson({'status': 'completed', 'outcome_uncertain': true});
    expect(uncertain.employeeStatus('employee-one'), 'unknown');
  });
  testWidgets('employee cards and approval total distinguish different waits', (tester) async {
    await show(tester, Api(), tasks: [
      for (final fields in <Map<String, Object?>>[
        {'title': '补充订单', 'attention_state': 'input_required'},
        {'title': '批准订单', 'approval_status': 'pending'},
        {'title': '核对订单', 'outcome_uncertain': true, 'approval_required': true},
      ]) MobileTaskSummary.fromJson({
        'status': 'waiting_user', 'employee_ids': ['employee-one'], ...fields,
      }),
      MobileTaskSummary.fromJson({'status': 'waiting_user'}),
    ]);
    final approvalCard = find.ancestor(of: find.text('待审批'), matching: find.byType(Card));
    expect(find.descendant(of: approvalCard, matching: find.text('1')), findsOneWidget);
    expect(find.text('等待补充信息 · 补充订单'), findsOneWidget);
    expect(find.text('待审批 · 批准订单'), findsOneWidget);
    expect(find.text('结果待核对 · 核对订单'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('native employee cards search without creating a WebView',
      (tester) async {
    final api = Api();
    await show(tester, api);
    expect(find.text('订单助理'), findsOneWidget);
    expect(find.byType(DesktopToolWebViewScreen), findsNothing);
    await tester.enterText(find.byType(TextField), '不存在');
    await tester.pump();
    expect(find.text('订单助理'), findsNothing);
    expect(find.text('暂无符合条件的员工'), findsOneWidget);
  });

  testWidgets('shows the host grant, refreshes after revocation and hides a foreign receipt', (tester) async {
    final api = Api();
    await show(tester, api);
    expect(find.text('当前生效 L4'), findsOneWidget);
    api.grant = {'owner_id': 'tenant:42', 'level': null, 'effective_autonomy_level': null};
    await tester.tap(find.byTooltip('刷新'));
    await tester.pumpAndSettle();
    expect(find.text('尚未授权'), findsOneWidget);
    api.grant = {'owner_id': 'tenant:99', 'effective_autonomy_level': 6};
    await tester.tap(find.byTooltip('刷新'));
    await tester.pumpAndSettle();
    expect(find.text('暂未同步'), findsOneWidget);
    expect(find.text('当前生效 L6'), findsNothing);
    expect(find.text('订单助理'), findsOneWidget);
  });

  testWidgets('switch updates only after desktop preference service confirms',
      (tester) async {
    final api = Api()..pending = Completer<Map<String, Object?>>();
    await show(tester, api);
    await tester.tap(find.byType(SwitchListTile));
    await tester.pump();
    expect(api.writes, [('employee-one', true)]);
    expect(tester.widget<SwitchListTile>(find.byType(SwitchListTile)).value,
        isFalse);
    api.enabled = true;
    api.pending!.complete(api.response());
    await tester.pumpAndSettle();
    expect(tester.widget<SwitchListTile>(find.byType(SwitchListTile)).value,
        isTrue);
  });

  testWidgets(
      'unknown preferences disable switches rather than inventing state',
      (tester) async {
    await show(tester, Api()..failPrefs = true);
    expect(tester.widget<SwitchListTile>(find.byType(SwitchListTile)).onChanged,
        isNull);
    expect(find.text('等待状态同步'), findsOneWidget);
    expect(find.text('订单助理'), findsOneWidget);
  });

  testWidgets(
      'account change removes previous employee data and rejects late save',
      (tester) async {
    final api = Api()..pending = Completer<Map<String, Object?>>();
    await show(tester, api);
    await tester.tap(find.byType(SwitchListTile));
    await tester.pump();
    await api.clearActiveAuth();
    await tester.pump();
    expect(find.text('订单助理'), findsNothing);
    expect(find.text('当前生效 L4'), findsNothing);
    expect(find.text('账号或连接已切换，请重新打开工作台'), findsOneWidget);
    api.enabled = true;
    api.pending!.complete(api.response());
    await tester.pumpAndSettle();
    expect(find.byType(SwitchListTile), findsNothing);
  });
}
