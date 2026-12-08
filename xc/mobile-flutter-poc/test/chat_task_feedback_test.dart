import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:cryptography/cryptography.dart';
import 'package:drift/native.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_session_store.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_repository.dart';
import 'package:xcagi_flutter_poc/src/data/offline/mobile_offline_store.dart';
import 'package:xcagi_flutter_poc/src/features/chat/chat_task_feedback.dart';
import 'package:xcagi_flutter_poc/src/models/conversation.dart';

// Widget registration installs Flutter's global 400-only HttpClient mock.
// Use the real loopback transport for the repository contract tests.
class _LoopbackTransport extends HttpOverrides {}

class _FeedbackRepository extends MobileRepository {
  _FeedbackRepository(MobileApiClient client, this.db) : super(client: client);
  final MobileOfflineStore db;
  Future<MobileOfflineStore?> Function(String?)? onOpen;
  @override
  Future<MobileOfflineStore?> openOfflineStore({String? expectedScope}) async =>
      onOpen == null ? db : await onOpen!(expectedScope);
}

void main() {
  group('original run feedback', () {
    late HttpServer server;
    late HttpClient http;
    late MobileApiClient api;
    late String base;
    const room = 'employee:orders:worker';
    final paths = <String>[], bodies = <Map<String, dynamic>>[];
    var replyStatus = 202, ready = true;
    var lostReplies = 0;
    String? wrongEvent;
    String? rejection;
    String? activeMod;
    late Map<String, dynamic> history, run;

    setUp(() async {
      paths.clear();
      bodies.clear();
      ready = true;
      lostReplies = 0;
      wrongEvent = null;
      rejection = null;
      activeMod = 'orders';
      replyStatus = 202;
      server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
      base = 'http://127.0.0.1:${server.port}/';
      http = _LoopbackTransport().createHttpClient(null);
      api = MobileApiClient(
          config: const MobileApiConfig(baseUrl: 'http://unused.invalid/'),
          httpClient: http,
          sessionStore: MemoryMobileSessionStore(MobileSessionData(
              accessToken: 'original-user',
              userId: 7,
              serverMode: 'lan',
              localBaseUrl: base)));
      history = {
        'success': true,
        'durable': true,
        'revision': 0,
        'id': room,
        'mod_id': 'orders',
        'active_turn': {
          'durable': true,
          'receipt_kind': 'run',
          'turn_id': 't1',
          'run_id': 'root',
          'status': 'running'
        }
      };
      run = {
        'success': true,
        'data': <String, dynamic>{
          'run_id': 'root',
          'status': 'running',
          'user_id': '7'
        },
        'feedback_target': {'session_id': room, 'turn_id': 't1'}
      };
      server.listen((req) async {
        paths.add(req.uri.path);
        final raw = await utf8.decodeStream(req);
        final authorized =
            req.headers.value('authorization') == 'Bearer original-user' &&
                req.headers.value('X-XCAGI-Active-Mod-Id') == activeMod;
        req.response.headers.contentType = ContentType.json;
        if (!authorized) {
          req.response.statusCode = 403;
          req.response.write('{"success":false}');
        } else if (req.uri.path.startsWith('/api/conversations/')) {
          expect(req.uri.queryParameters['turn_id'], 't1');
          req.response.write(jsonEncode(history));
        } else if (req.uri.path.endsWith('/events')) {
          final id = bodies.first['request_id'];
          final key = (await Sha256()
                  .hash(utf8.encode(jsonEncode({'owner': '7', 'turn_id': id}))))
              .bytes
              .map((b) => b.toRadixString(16).padLeft(2, '0'))
              .join();
          req.response.write(jsonEncode({
            'success': true,
            'data': [
              {
                'event_id': 'stored-event',
                'event_type': 'runtime.input_answered',
                'run_id': wrongEvent == 'run' ? 'other' : 'root',
                'data': {'request_key': wrongEvent == 'request' ? 'other' : key}
              }
            ]
          }));
        } else if (req.method == 'GET') {
          req.response.write(jsonEncode(run));
        } else {
          final body = jsonDecode(raw) as Map<String, dynamic>;
          bodies.add(body);
          if (lostReplies > 0) {
            lostReplies--;
            final terminal = Map<String, dynamic>.from(
                history.remove('active_turn') ?? history['turn_receipt']);
            terminal['status'] = 'completed';
            history['turn_receipt'] = terminal;
            run['data']['status'] = 'completed';
            run.remove('feedback_target');
            final socket = await req.response.detachSocket(writeHeaders: false);
            socket.destroy();
            return;
          }
          req.response.statusCode = replyStatus;
          if (rejection != null) {
            req.response
                .write(jsonEncode({'success': false, 'error_code': rejection}));
            await req.response.close();
            return;
          }
          req.response.write(jsonEncode({
            'success': true,
            'data': {'run_id': 'root', 'status': run['data']['status']},
            'feedback_receipt': {
              'request_id': ready ? body['request_id'] : 'wrong',
              'event_id': 'stored-event'
            }
          }));
        }
        await req.response.close();
      });
    });

    tearDown(() async {
      api.dispose();
      http.close(force: true);
      await server.close(force: true);
    });

    test(
        'same actor and Mod bind deduplicated retries after reopening the repository',
        () async {
      final db = MobileOfflineStore.forExecutor(NativeDatabase.memory());
      addTearDown(db.close);
      final repo = _FeedbackRepository(api, db);
      final target = await repo.chatFeedbackTarget(
          const ConversationItem(
              id: room,
              type: ConversationType.aiTask,
              title: '员工',
              subtitle: '',
              timestampText: ''),
          't1');
      expect(target, isNotNull);
      ready = false;
      await expectLater(repo.sendChatFeedback(target!, '改用可售库存'),
          throwsA(isA<MobileApiException>()));
      await repo.dispose();
      final reopened = _FeedbackRepository(api, db);
      addTearDown(reopened.dispose);
      ready = true;
      await reopened.sendChatFeedback(target, '改用可售库存');
      await reopened.sendChatFeedback(target, '下一条反馈');
      expect(bodies.map((b) => b['request_id']).toSet(), hasLength(2));
      expect(bodies[0], bodies[1]);
      expect(
          bodies.last['runtime_context'], {'queued_feedback_for_turn': 't1'});
      expect(paths.where((p) => p.endsWith('/resume')),
          everyElement('/api/agent/runs/root/resume'));
      replyStatus = 200;
      await expectLater(api.submitOriginalFeedback(target, '补充', 'fixed'),
          throwsA(isA<MobileApiException>()));
      final count = bodies.length;
      await api.clearActiveAuth();
      await expectLater(api.submitOriginalFeedback(target, '撤权后', 'new'),
          throwsA(isA<MobileApiException>()));
      expect(bodies, hasLength(count));
    });

    test('original no-Mod host receipt replays the same event after completion',
        () async {
      activeMod = null;
      history['id'] = 'assistant';
      history['mod_id'] = '';
      history['active_turn']['status'] = 'queued';
      history['active_turn']['requires_reconciliation'] = false;
      run['data']['status'] = 'queued';
      run['feedback_target']['session_id'] = 'assistant';
      final db = MobileOfflineStore.forExecutor(NativeDatabase.memory());
      addTearDown(db.close);
      final repo = _FeedbackRepository(api, db);
      addTearDown(repo.dispose);
      const conversation = ConversationItem(
          id: 'assistant',
          type: ConversationType.pinnedAssistant,
          title: '小X',
          subtitle: '',
          timestampText: '');
      final target = await repo.chatFeedbackTarget(conversation, 't1');
      expect(target, isNotNull);
      lostReplies = 1;
      await repo.sendChatFeedback(target!, '保留原任务');
      expect(bodies, hasLength(2));
      expect(bodies.first, bodies.last);
      expect(history['turn_receipt']['status'], 'completed');
      expect(await repo.chatFeedbackTarget(conversation, 't1'), isNull);
    });

    test(
        'two lost replies then restart discovers the terminal event using GET only',
        () async {
      final db = MobileOfflineStore.forExecutor(NativeDatabase.memory());
      addTearDown(db.close);
      final repo = _FeedbackRepository(api, db);
      const conversation = ConversationItem(
          id: room,
          type: ConversationType.aiTask,
          title: '员工',
          subtitle: '',
          timestampText: '');
      final target = (await repo.chatFeedbackTarget(conversation, 't1'))!;
      lostReplies = 2;
      await expectLater(
          repo.sendChatFeedback(target, '保留原任务'), throwsA(anything));
      await repo.dispose();
      expect(bodies, hasLength(2));
      expect(bodies.first, bodies.last);
      final reopened = _FeedbackRepository(api, db);
      addTearDown(reopened.dispose);
      final priorCount = paths.length;
      expect(
          await reopened.chatFeedbackTarget(conversation, 'other-turn',
              pendingOnly: true),
          isNull);
      expect(paths, hasLength(priorCount));
      history['turn_receipt']['run_id'] = 'foreign-root';
      expect(
          await reopened.chatFeedbackTarget(conversation, 't1',
              pendingOnly: true),
          isNull);
      history['turn_receipt']['run_id'] = 'root';
      final recovered = (await reopened.chatFeedbackTarget(conversation, 't1',
          pendingOnly: true))!;
      expect(recovered.acceptsFeedback, isFalse);
      expect(recovered.pendingRequestId, bodies.first['request_id']);
      final count = bodies.length;
      await expectLater(reopened.sendChatFeedback(recovered, '替换'),
          throwsA(isA<MobileApiException>()));
      for (final invalid in ['run', 'request']) {
        wrongEvent = invalid;
        expect(await reopened.readChatFeedbackReceipt(recovered), isFalse);
      }
      wrongEvent = null;
      expect(await reopened.readChatFeedbackReceipt(recovered), isTrue);
      expect(
          await reopened.chatFeedbackTarget(conversation, 't1',
              pendingOnly: true),
          isNull);
      expect(bodies, hasLength(count));
      expect(paths.where((p) => p.endsWith('/events')), hasLength(3));
    });

    test('host code point limit is checked before claiming or posting',
        () async {
      final db = MobileOfflineStore.forExecutor(NativeDatabase.memory());
      addTearDown(db.close);
      final repo = _FeedbackRepository(api, db);
      addTearDown(repo.dispose);
      const conversation = ConversationItem(
          id: room,
          type: ConversationType.aiTask,
          title: '员工',
          subtitle: '',
          timestampText: '');
      final target = (await repo.chatFeedbackTarget(conversation, 't1'))!;
      final long = List.filled(8001, 'e\u0301').join();
      expect(long.runes.length, 16002);
      await expectLater(repo.sendChatFeedback(target, long),
          throwsA(isA<MobileApiException>()));
      expect(bodies, isEmpty);
      expect(
          await repo.chatFeedbackTarget(conversation, 't1', pendingOnly: true),
          isNull);
      await repo.sendChatFeedback(target, List.filled(8000, 'e\u0301').join());
      expect(bodies, hasLength(1));
    });

    for (final error in [
      'invalid_request',
      'owner_changed',
      'wrong_status',
      'prior_claim'
    ]) {
      test('only a fresh confirmed invalid_request releases the claim: $error',
          () async {
        final db = MobileOfflineStore.forExecutor(NativeDatabase.memory());
        addTearDown(db.close);
        final repo = _FeedbackRepository(api, db);
        addTearDown(repo.dispose);
        const conversation = ConversationItem(
            id: room,
            type: ConversationType.aiTask,
            title: '员工',
            subtitle: '',
            timestampText: '');
        final target = (await repo.chatFeedbackTarget(conversation, 't1'))!;
        if (error == 'prior_claim') {
          ready = false;
          await expectLater(repo.sendChatFeedback(target, '原文'),
              throwsA(isA<MobileApiException>()));
          ready = true;
        }
        rejection = error == 'owner_changed' ? error : 'invalid_request';
        replyStatus = error == 'wrong_status' ? 403 : 409;
        await expectLater(repo.sendChatFeedback(target, '原文'),
            throwsA(isA<MobileApiException>()));
        final pending = await repo.chatFeedbackTarget(conversation, 't1',
            pendingOnly: true);
        if (error == 'invalid_request') {
          expect(pending, isNull);
          rejection = null;
          replyStatus = 202;
          await repo.sendChatFeedback(target, '改短后');
          expect(bodies.first['request_id'], isNot(bodies.last['request_id']));
        } else {
          expect(pending?.pendingRequestId, bodies.first['request_id']);
        }
      });
    }

    test(
        'switching actor while the store opens leaves both namespaces untouched',
        () async {
      final oldDb = MobileOfflineStore.forExecutor(NativeDatabase.memory());
      final newDb = MobileOfflineStore.forExecutor(NativeDatabase.memory());
      addTearDown(oldDb.close);
      addTearDown(newDb.close);
      final repo = _FeedbackRepository(api, oldDb);
      addTearDown(repo.dispose);
      const conversation = ConversationItem(
          id: room,
          type: ConversationType.aiTask,
          title: '员工',
          subtitle: '',
          timestampText: '');
      final target = (await repo.chatFeedbackTarget(conversation, 't1'))!;
      final opening = Completer<void>(), switched = Completer<void>();
      repo.onOpen = (scope) async {
        opening.complete();
        await switched.future;
        return newDb;
      };
      final send = repo.sendChatFeedback(target, '之前账号的要求');
      final failed =
          expectLater(send, throwsA(isA<MobileRepositoryException>()));
      await opening.future;
      await api.clearActiveAuth();
      switched.complete();
      await failed;
      final key = jsonEncode(
          [target.storageScope!.split(':').last, 'orders', room, 't1']);
      expect(await oldDb.pendingFeedbackRequest(key), isNull);
      expect(await newDb.pendingFeedbackRequest(key), isNull);
      expect(bodies, isEmpty);
    });

    for (final mismatch in [
      'actor-mod',
      'receipt-turn',
      'receipt-kind',
      'uncertain',
      'run',
      'session',
      'turn',
      'child',
      'completed',
      'missing'
    ]) {
      test('rejects $mismatch before offering feedback', () async {
        switch (mismatch) {
          case 'actor-mod':
            history['mod_id'] = 'other';
            break;
          case 'receipt-turn':
            history['active_turn']['turn_id'] = 'other';
            break;
          case 'receipt-kind':
            history['active_turn']['receipt_kind'] = 'turn';
            break;
          case 'uncertain':
            history['active_turn']['requires_reconciliation'] = true;
            break;
          case 'run':
            run['data']['run_id'] = 'different';
            break;
          case 'session':
            run['feedback_target']['session_id'] = 'other';
            break;
          case 'turn':
            run['feedback_target']['turn_id'] = 'other';
            break;
          case 'child':
            run['data']['metadata'] = {
              'runtime_context': {'parent_run_id': 'parent'}
            };
            break;
          case 'completed':
            run['data']['status'] = 'completed';
            break;
          case 'missing':
            run.remove('feedback_target');
            break;
        }
        expect(await api.originalFeedbackTarget(room, 't1', modId: 'orders'),
            isNull);
        expect(bodies, isEmpty);
      });
    }
  });

  testWidgets(
      'only a verified original row exposes feedback and it waits for its receipt',
      (tester) async {
    var available = false, submitted = 0;
    final reply = Completer<void>();
    Future<ChatFeedbackAction?> resolve() async {
      if (!available) {
        return null;
      }
      return ChatFeedbackAction(submit: (text) async {
        expect(text, '改用可售库存');
        submitted++;
        await reply.future;
      });
    }

    Future<void> mount(ChatDeliveryStatus status) async {
      await tester.pumpWidget(MaterialApp(
          home: Scaffold(
              body: ChatTaskFeedback(resolve: resolve, status: status))));
      await tester.pump();
    }

    await mount(ChatDeliveryStatus.sending);
    expect(find.text('补充原任务'), findsNothing);
    available = true;
    await mount(ChatDeliveryStatus.pending);
    await tester.tap(find.text('补充原任务'));
    await tester.pump();
    await tester.enterText(find.byType(TextField), '改用可售库存');
    await tester.tap(find.text('提交补充'));
    await tester.pump();
    expect(submitted, 1);
    expect(find.text('原任务已收到补充。'), findsNothing);
    available = false;
    reply.complete();
    await tester.pumpAndSettle();
    expect(find.text('原任务已收到补充。'), findsOneWidget);
    expect(find.text('补充原任务'), findsNothing);
  });
  testWidgets('terminal row checks the pending receipt without a composer',
      (tester) async {
    var reads = 0, pending = true;
    await tester.pumpWidget(MaterialApp(
        home: Scaffold(
            body: ChatTaskFeedback(
      status: ChatDeliveryStatus.sent,
      resolve: () async => pending
          ? ChatFeedbackAction(readReceipt: () async {
              reads++;
              pending = false;
              return true;
            })
          : null,
    ))));
    await tester.pump();
    expect(find.text('补充原任务'), findsNothing);
    expect(find.byType(TextField), findsNothing);
    await tester.tap(find.text('核对补充回执'));
    await tester.pumpAndSettle();
    expect(reads, 1);
    expect(find.text('原任务已收到补充。'), findsOneWidget);
  });
  testWidgets('keeps the full pasted feedback for validation and correction',
      (tester) async {
    final sent = <String>[];
    await tester.pumpWidget(MaterialApp(
        home: Scaffold(
            body: ChatTaskFeedback(
      status: ChatDeliveryStatus.pending,
      resolve: () async => ChatFeedbackAction(submit: (text) async {
        sent.add(text);
      }),
    ))));
    await tester.pump();
    await tester.tap(find.text('补充原任务'));
    await tester.pump();
    final boundary = List.filled(15999, '𠮷').join() + '好';
    for (final pasted in [
      boundary + '字',
      List.filled(8001, 'e\u0301').join()
    ]) {
      await tester.enterText(find.byType(TextField), pasted);
      await tester.tap(find.text('提交补充'));
      await tester.pump();
      expect(sent, isEmpty);
      expect(tester.widget<TextField>(find.byType(TextField)).controller!.text,
          pasted);
      expect(
          find.textContaining('当前为 ${pasted.runes.length} 个'), findsOneWidget);
    }
    await tester.enterText(find.byType(TextField), boundary);
    await tester.tap(find.text('提交补充'));
    await tester.pumpAndSettle();
    expect(sent, [boundary]);
  });
}
