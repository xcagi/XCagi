import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_markdown_plus/flutter_markdown_plus.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_models.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_session_store.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_repository.dart';
import 'package:xcagi_flutter_poc/src/data/offline/mobile_offline_store.dart';
import 'package:xcagi_flutter_poc/src/features/chat/chat_screen.dart';
import 'package:xcagi_flutter_poc/src/models/conversation.dart';
import 'package:xcagi_flutter_poc/src/theme/app_theme.dart';

const _base = 'https://example.invalid/';
const _conversation = ConversationItem(
  id: 'mobile-42',
  type: ConversationType.pinnedAssistant,
  title: '小C',
  subtitle: '',
  timestampText: '',
);

class _Api extends MobileApiClient {
  _Api()
      : super(
          sessionStore: MemoryMobileSessionStore(
            MobileSessionData.empty.copyWith(
              userId: 1,
              accessToken: 'test-account',
            ),
          ),
        );

  Completer<String>? delayedReply;
  void Function(String)? emit;
  int remainingReads = 0;
  final blockedRead = Completer<String>();
  final sentModes = <String?>[];
  final downloads = <String>[];

  @override
  Future<List<int>> workspaceFileRequest(String path, {
    Map<String, String> query = const {}, List<int>? upload, String name = '',
    String field = 'file', required int expectedGeneration, required String expectedBase,
    String activeModId = '',
  }) async {
    expectSync(expectedGeneration, authGeneration);
    expectSync(expectedBase, _base);
    downloads.add(path);
    throw StateError('test download stopped');
  }

  @override
  Future<String> resolveSessionBaseUrl() async {
    if (remainingReads > 0 && --remainingReads == 0) {
      return blockedRead.future;
    }
    return _base;
  }

  @override
  Future<String> streamChat(
    String message, {
    String? sessionId,
    int userId = 0,
    String idempotencyKey = '',
    bool resumeOnly = false,
    ({String mode, int generation, String base, String sessionId})? approval,
    List<Map<String, String>> recentMessages = const [],
    void Function(String token)? onToken,
  }) async {
    expect(sessionId, _conversation.id);
    expect(resumeOnly, isFalse);
    sentModes.add(approval?.mode);
    emit = onToken;
    if (delayedReply != null) return delayedReply!.future;
    return '收到';
  }
}

class _Repository extends MobileRepository {
  _Repository(_Api api) : super(client: api);

  @override
  Future<MobileOfflineStore?> openOfflineStore({String? expectedScope}) async =>
      null;

  @override
  Future<List<ChatMessage>> loadInitialMessages(
    ConversationItem conversation,
  ) async =>
      [];

  @override
  Future<MobileMeData> loadMe() async => MobileMeData.adminFallback();
}

Future<_Api> _openApproval(WidgetTester tester) async {
  final api = _Api();
  final repository = _Repository(api);
  addTearDown(api.dispose);
  addTearDown(repository.dispose);
  await tester.pumpWidget(
    MaterialApp(
      theme: AppTheme.light(),
      home: ChatScreen(
        conversation: _conversation,
        initialMessages: const [],
        repository: repository,
      ),
    ),
  );
  await tester.pumpAndSettle();
  await tester.tap(find.byTooltip('下一轮：审批'));
  await tester.pumpAndSettle();
  return api;
}

Future<void> _backgroundAndReturn(WidgetTester tester) async {
  for (final state in [
    AppLifecycleState.inactive,
    AppLifecycleState.hidden,
    AppLifecycleState.paused,
    AppLifecycleState.hidden,
    AppLifecycleState.inactive,
    AppLifecycleState.resumed,
  ]) {
    tester.binding.handleAppLifecycleStateChanged(state);
  }
  await tester.pumpAndSettle();
}

Future<void> _send(WidgetTester tester) async {
  await tester.enterText(find.byType(TextField).last, '测试消息');
  await tester.pump();
  await tester.tap(find.byTooltip('发送'));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('chat only downloads local run artifacts in the active account', (tester) async {
    final api = _Api()..delayedReply = Completer<String>();
    final repo = _Repository(api);
    addTearDown(api.dispose);
    addTearDown(repo.dispose);
    await tester.pumpWidget(MaterialApp(theme: AppTheme.light(), home: ChatScreen(
      conversation: _conversation, initialMessages: const [], repository: repo)));
    await tester.pumpAndSettle();
    const path = '/api/agent/runs/run_42/artifacts/docx_1';
    api.delayedReply!.complete('[memo.docx]($path)');
    await _send(tester);
    final tap = tester.widget<MarkdownBody>(find.byType(MarkdownBody).last).onTapLink!;
    tap('memo.docx', 'https://example.invalid$path', '');
    tap('memo.docx', '$path/../other', '');
    await tester.pump();
    expect(api.downloads, isEmpty);
    tap('memo.docx', path, '');
    await tester.pumpAndSettle();
    expect(api.downloads, ['api/mobile/v1/workspace/agent/runs/run_42/artifacts/docx_1']);
  });

  testWidgets('stream stays visible until the reader scrolls up', (tester) async {
    final api = _Api()..delayedReply = Completer<String>();
    final repo = _Repository(api);
    addTearDown(api.dispose);
    addTearDown(repo.dispose);
    await tester.pumpWidget(MaterialApp(theme: AppTheme.light(), home: ChatScreen(
      conversation: _conversation, initialMessages: const [], repository: repo)));
    await tester.pumpAndSettle();
    await _send(tester);
    final lines = List.generate(50, (i) => 'line $i').join('\n');
    api.emit!(lines);
    await tester.pumpAndSettle();
    final list = find.byType(CustomScrollView).first;
    final position = tester.state<ScrollableState>(
        find.descendant(of: list, matching: find.byType(Scrollable)).first).position;
    expect(position.maxScrollExtent, greaterThan(0));
    expect(position.extentAfter, lessThan(2));
    await tester.drag(list, const Offset(0, 260));
    await tester.pumpAndSettle();
    final before = position.pixels;
    api.emit!('\n$lines');
    await tester.pumpAndSettle();
    expect(position.extentAfter, greaterThan(100));
    expect(position.pixels, closeTo(before, 1));
    api.delayedReply!.complete('$lines\n$lines');
    await tester.pumpAndSettle();
  });

  for (final mode in ['auto', 'full']) {
    final full = mode == 'full';
    final option = full ? '全权限自动（仍受服务端安全约束）' : '自动审批（仍受服务端授权）';

    testWidgets(
      '$mode expires across background while the final connection check is pending',
      (tester) async {
        final api = await _openApproval(tester);
        if (full) {
          await tester.tap(find.text(option));
          await tester.pumpAndSettle();
        }
        // Each scope read resolves the base once. The last read checks the
        // original connection immediately before writing the one-turn choice.
        api.remainingReads = full ? 2 : 3;
        await tester.tap(find.text(full ? '确认' : option));
        await tester.pumpAndSettle();
        expect(api.remainingReads, 0);
        await _backgroundAndReturn(tester);
        api.blockedRead.complete(_base);
        await tester.pumpAndSettle();
        expect(find.byTooltip('下一轮：审批'), findsOneWidget);
        await _send(tester);
        expect(api.sentModes, [null]);
      },
    );

    testWidgets('$mode in foreground applies to exactly one new turn', (
      tester,
    ) async {
      final api = await _openApproval(tester);
      await tester.tap(find.text(option));
      await tester.pumpAndSettle();
      if (full) {
        await tester.tap(find.text('确认'));
        await tester.pumpAndSettle();
      }
      await _send(tester);
      await _send(tester);
      expect(api.sentModes, [mode, null]);
    });
  }

  testWidgets(
    'selection dialog from an earlier foreground cannot grant approval',
    (tester) async {
      final api = await _openApproval(tester);
      await _backgroundAndReturn(tester);
      await tester.tap(find.text('自动审批（仍受服务端授权）'));
      await tester.pumpAndSettle();
      await _send(tester);
      expect(api.sentModes, [null]);
    },
  );
}
