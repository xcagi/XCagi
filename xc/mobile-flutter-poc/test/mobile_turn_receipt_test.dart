import 'dart:convert';
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_session_store.dart';

void main() {
  late HttpServer server;
  late HttpClient http;
  late MobileApiClient api;
  final methods = <String>[];
  final approvalModes = <Object?>[];
  Map<String, Object?> receipt = {};
  String? doneState;
  Map<String, Object?>? event;
  String? cachedText;
  bool replay = false;
  String expectedReadPath = '/api/conversations/session-1';
  bool losePostResponse = false;
  setUp(() async {
    methods.clear();
    approvalModes.clear();
    doneState = null;
    event = null;
    cachedText = null;
    replay = false;
    expectedReadPath = '/api/conversations/session-1';
    losePostResponse = false;
    receipt = {'turn_id': 'original-turn', 'run_id': 'original-run',
      'status': 'completed', 'message': '已核对原结果'};
    server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    http = HttpClient();
    api = MobileApiClient(
        config: MobileApiConfig(baseUrl: 'http://127.0.0.1:${server.port}/'),
        sessionStore: MemoryMobileSessionStore(), httpClient: http);
    server.listen((request) async {
      methods.add(request.method);
      if (request.method == 'POST') {
        final body = jsonDecode(await utf8.decodeStream(request)) as Map;
        final context = body['context'] ?? body;
        approvalModes.add(context['chat_approval_mode']);
        expect(context['turn_id'], 'original-turn');
        expect(context['idempotency_key'], 'original-turn');
        if (losePostResponse) {
          (await request.response.detachSocket(writeHeaders: false)).destroy();
          return;
        }
        request.response.headers.contentType =
            ContentType('text', 'event-stream', charset: 'utf-8');
        if (replay) request.response.write('id: 7\n');
        request.response.write('data: {"type":"token","text":"partial"}\n\n');
        if (event != null) request.response.write('data: ${jsonEncode(event)}\n\n');
        if (doneState != null) {
          request.response.write('data: ${jsonEncode({'type': 'done', 'result': {
            'success': doneState != 'queued', 'execution_state': doneState, 'run_id': 'original-run', 'response': '尚未完成'
          }})}\n\n');
        }
      } else if (request.uri.path == '/api/ai/chat/stream/resume') {
        expect(request.uri.queryParameters, {'turn_id': 'original-turn', 'after': '7'});
        request.response.write('id: 8\ndata: {"type":"done","result":{"response":"finished"}}\n\n');
      } else if (request.uri.path == '/api/agent/runs/original-run/events/stream') {
        for (final pair in [('other','a'), ('original-turn','b'), ('original-turn','b')]) {
          final event = {'event_id': pair.$2,'run_id':'original-run','event_type':'runtime.model.delta',
            'data':{'reply':'output','harness':{'turn_id':pair.$1}}};
          request.response.write('data: ${jsonEncode(event)}\n\n');
        }
      } else {
        expect(request.uri.path, expectedReadPath);
        expect(request.uri.queryParameters['turn_id'], 'original-turn');
        request.response.headers.contentType = ContentType.json;
        request.response.write(jsonEncode({'success': true, 'turn_receipt': receipt,
          'id': request.uri.queryParameters['conversation_id'] ?? request.uri.pathSegments.last,
          'mod_id': '', 'durable': true,
          if (cachedText != null) 'messages': [{'role': 'assistant', 'turn_id': 'original-turn', 'content': cachedText}]}));
      }
      await request.response.close();
    });
  });
  tearDown(() async {
    api.dispose();
    http.close(force: true);
    await server.close(force: true);
  });

  test('a traced direct reply finishes on SSE without a receipt lookup', () async {
    final result = {'success': true, 'run_id': 'trace', 'response': '你好',
      'data': {'action': 'chat_reply', 'lane': 'direct', 'agent_run_id': 'trace'}};
    event = {'type': 'done', 'turn_id': 'original-turn', 'result': result};
    expect(await api.streamChat('hi', sessionId: 'session-1', idempotencyKey: 'original-turn'), '你好');
    expect(methods, ['POST']);
    expect(() => chatReceiptText({...result, 'pending_approval': true}, 'original-turn', ''),
        throwsA(isA<MobileApiException>()));
  });

  test('interruption reads the same turn without repeating the request', () async {
    event = {'type': 'error', 'code': 'STREAM_INTERRUPTED'};
    receipt = {};
    cachedText = '原回复';
    expect(await api.streamChat('hi', sessionId: 'session-1', idempotencyKey: 'original-turn'), '原回复');
    expect(methods, ['POST', 'GET']);
  });

  test('partial SSE resumes the exact cursor without another POST', () async {
    replay = true;
    expect(await api.streamChat('hi', sessionId: 'session-1', idempotencyKey: 'original-turn'), 'finished');
    expect(methods, ['POST', 'GET']);
  });

  test('run observation ignores other turns and repeated events', () async {
    receipt.addAll({'durable': true, 'receipt_kind': 'run', 'status': 'running'});
    expect(await api.assistantProgress('session-1', 'original-turn', api.authGeneration).toList(), ['output']);
    expect(methods, ['GET', 'GET']);
  });

  test('final durable reply outranks a stored queue acknowledgement', () async {
    receipt['durable'] = true;
    cachedText = '已受理';
    expect(await api.streamChat('', sessionId: 'session-1', idempotencyKey: 'original-turn', resumeOnly: true), '已核对原结果');
  });

  test('active run outranks its stored queue acknowledgement', () async {
    cachedText = '已受理';
    receipt['status'] = 'running';
    await expectLater(api.streamChat('', sessionId: 'session-1', idempotencyKey: 'original-turn', resumeOnly: true),
        throwsA(isA<MobileApiException>().having((e) => e.errorCode, 'code', 'CHAT_RECEIPT_PENDING')));
    expect(methods, ['GET']);
  });

  test('EOF reads the matching original turn once without another POST', () async {
    expect(await api.streamChat('写入订单', sessionId: 'session-1',
        idempotencyKey: 'original-turn'), '已核对原结果');
    expect(methods, ['POST', 'GET']);
  });

  for (final id in ['pinned:assistant', 'mobile-42']) {
  for (final mode in ['auto', 'full']) {
    test('$id forwards $mode only on a new turn', () async {
      expectedReadPath = '/api/conversations/${Uri.encodeComponent(id)}';
      final base = await api.resolveSessionBaseUrl();
      final approval = (mode: mode, generation: api.authGeneration, base: base, sessionId: id);
      // HttpServer URI path may decode the colon; the expected path uses the
      // same Uri parser as the request.
      expectedReadPath = Uri.parse(expectedReadPath).path;
      expect(await api.streamChat('执行任务', sessionId: id,
          idempotencyKey: 'original-turn', approval: approval), '已核对原结果');
      expect(approvalModes, [mode]);
      expect(methods, ['POST', 'GET']);
      methods.clear();
      approvalModes.clear();
      expect(await api.streamChat('', sessionId: id,
          idempotencyKey: 'original-turn', resumeOnly: true, approval: approval), '已核对原结果');
      expect(methods, ['GET']);
      expect(approvalModes, isEmpty);
    });
  }

  }
  test('approval selection cannot cross connection or conversation', () async {
    final base = await api.resolveSessionBaseUrl();
    final approval = (mode: 'auto', generation: api.authGeneration, base: base, sessionId: 'pinned:assistant');
    await expectLater(api.streamChat('执行', sessionId: 'session-1',
        idempotencyKey: 'original-turn', approval: approval), throwsA(isA<MobileApiException>()));
    await expectLater(api.streamChat('执行', sessionId: 'pinned:assistant',
        idempotencyKey: 'original-turn',
        approval: (mode: 'auto', generation: api.authGeneration - 1, base: base, sessionId: 'pinned:assistant')),
        throwsA(isA<MobileApiException>()));
    expect(methods, isEmpty);
  });

  test('manual reconciliation only reads the original turn', () async {
    expect(await api.streamChat('写入订单', sessionId: 'session-1',
        idempotencyKey: 'original-turn', resumeOnly: true), '已核对原结果');
    expect(methods, ['GET']);
  });

  test('employee approval stays on the chosen turn and session', () async {
    final approval = (mode: 'full', generation: api.authGeneration,
        base: await api.resolveSessionBaseUrl(), sessionId: 'session-1');
    Future<String> send(String id, {bool resume = false}) => api.streamEmployeeChat(
        message: '提问', employeeId: 'worker', modId: 'admin-duty-employees',
        conversationId: id, approval: approval, resumeOnly: resume, idempotencyKey: 'original-turn');
    await expectLater(send('other'), throwsA(isA<MobileApiException>()));
    await send('session-1');
    await send('session-1', resume: true);
    expect(approvalModes, ['full']);
    expect(methods, ['POST', 'GET', 'GET']);
  });

  test('employee EOF reads its original stable turn without resending', () async {
    expect(await api.streamEmployeeChat(message: '执行员工任务', employeeId: 'worker',
        modId: 'mod-1', conversationId: 'session-1', idempotencyKey: 'original-turn'), '已核对原结果');
    expect(methods, ['POST', 'GET']);
  });

  test('employee completed receipt returns without a second request', () async {
    doneState = 'completed';
    final tokens = <String>[];
    expect(await api.streamEmployeeChat(message: '执行员工任务', employeeId: 'worker',
        modId: 'mod-1', conversationId: 'session-1', idempotencyKey: 'original-turn',
        onToken: tokens.add), '尚未完成');
    expect(tokens, ['partial']);
    expect(methods, ['POST']);
  });

  test('employee resume never opens a new execution stream', () async {
    expect(await api.streamEmployeeChat(message: '', employeeId: 'worker',
        modId: 'mod-1', conversationId: 'session-1', idempotencyKey: 'original-turn',
        resumeOnly: true), '已核对原结果');
    expect(methods, ['GET']);
  });

  for (final status in ['queued', 'waiting_approval', 'waiting_input', 'unknown']) {
    test('employee done delivery does not confirm $status', () async {
      doneState = status;
      await expectLater(api.streamEmployeeChat(message: '执行', employeeId: 'worker',
          modId: 'mod-1', conversationId: 'session-1', idempotencyKey: 'original-turn'),
          throwsA(isA<MobileApiException>().having((error) => error.errorCode, 'code', 'CHAT_RECEIPT_PENDING')));
      expect(methods, ['POST']);
    });
  }

  test('LAN super stream EOF reads the original tool turn without JSON fallback', () async {
    expectedReadPath = '/${XcagiMobileEndpoints.superEmployeeMessages('codex')}';
    expect(await api.streamSuperEmployeeMessage('codex', '执行',
        conversationId: 'session-1', idempotencyKey: 'original-turn'), '已核对原结果');
    expect(methods, ['POST', 'GET']);
  });

  test('LAN JSON response loss uses its original turn GET and never repeats POST', () async {
    expectedReadPath = '/${XcagiMobileEndpoints.superEmployeeMessages('codex')}';
    losePostResponse = true;
    final result = await api.postSuperEmployeeMessage('codex', '执行',
        conversationId: 'session-1', idempotencyKey: 'original-turn');
    expect(result.data?['response'], '已核对原结果');
    expect(result.data?['execution_state'], 'completed');
    expect(methods, ['POST', 'GET']);
  });

  test('LAN readback stays on the stored endpoint and does not submit text', () async {
    expectedReadPath = '/${XcagiMobileEndpoints.superEmployeeMessages('codex')}';
    final base = 'http://127.0.0.1:${server.port}/';
    expect(await api.readSuperEmployeeTurn(tool: 'codex', conversationId: 'session-1',
        idempotencyKey: 'original-turn', baseUrl: base, expectedConnectionBase: base), '已核对原结果');
    expect(methods, ['GET']);
  });

  test('relay request lookup is a GET carrying the original relay and request key', () async {
    final relayServer = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final base = 'http://127.0.0.1:${relayServer.port}/';
    final relayMethods = <String>[];
    relayServer.listen((request) async {
      relayMethods.add(request.method);
      expect(request.uri.path, '/${XcagiMobileEndpoints.relayTasks}');
      expect(request.uri.queryParameters, {'relay_id': 'original-relay', 'client_request_id': 'original-turn'});
      request.response.headers.contentType = ContentType.json;
      request.response.write(jsonEncode({'success': true, 'data': {'task': {
        'task_id': 'original-task', 'relay_id': 'original-relay',
        'client_request_id': 'original-turn', 'status': 'unknown', 'result': {},
      }}}));
      await request.response.close();
    });
    final relayApi = MobileApiClient(config: MobileApiConfig(baseUrl: base),
        sessionStore: MemoryMobileSessionStore());
    try {
      final result = await relayApi.relayTaskByRequest(relayId: 'original-relay',
          clientRequestId: 'original-turn', baseUrl: base, expectedConnectionBase: base);
      expect((result.data?['task'] as Map)['task_id'], 'original-task');
      expect(relayMethods, ['GET']);
    } finally {
      relayApi.dispose();
      await relayServer.close(force: true);
    }
  });

  for (final status in ['queued', 'waiting_approval', 'waiting_input', 'waiting_auth', 'blocked', 'unknown']) {
    test('done delivery does not mean task $status completed', () async {
      doneState = status;
      await expectLater(api.streamChat('执行', sessionId: 'session-1', idempotencyKey: 'original-turn'),
          throwsA(isA<MobileApiException>().having((error) => error.errorCode, 'code', 'CHAT_RECEIPT_PENDING')));
      expect(methods, ['POST']);
    });
  }

  test('a server-authoritative durable text turn does not require a tool run', () async {
    receipt.remove('run_id');
    receipt.addAll({'receipt_kind': 'turn', 'durable': true});
    expect(await api.streamChat('你好', sessionId: 'session-1',
        idempotencyKey: 'original-turn', resumeOnly: true), '已核对原结果');
    expect(methods, ['GET']);
  });

  test('attachment reconciliation does not need old upload credentials', () async {
    expect(await api.streamAttachmentChat('', conversationId: 'session-1',
        idempotencyKey: 'original-turn', resumeOnly: true, attachments: const [
          MobileChatAttachment(uploadId: 'expired', name: 'report.csv',
              baseUrl: 'https://old-upload.example/', authGeneration: -1, conversationId: 'old-session'),
        ]), '已核对原结果');
    expect(methods, ['GET']);
  });

  test('completed chat is independent of the business verdict but preserves approvals', () {
    final business = <String, Object?>{'protocol': 'xcagi.business-harness.v1',
      'status': 'reply_completed', 'reply_completed': true, 'success': false};
    final reply = {'execution_state': 'completed', 'response': '正文', 'business_result': business};
    expect(chatReceiptText(reply, 'turn', ''), '正文');
    business['pending_approval'] = true;
    expect(() => chatReceiptText(reply, 'turn', ''), throwsA(isA<MobileApiException>()));
  });

  for (final envelope in ['data', 'result', 'payload', 'business_result']) {
    test('inner $envelope pending overrides outer completed', () {
      expect(() => chatReceiptText({'execution_state': 'completed', 'success': true,
        envelope: {'execution_state': 'running', 'requires_reconciliation': true}}, 'original-turn', '不可冒充成功'),
        throwsA(isA<MobileApiException>().having((error) => error.body['execution_state'], 'state', 'unknown')));
    });
  }

  test('execution identity without a terminal state never confirms completion', () {
    expect(() => chatReceiptText({'success': true, 'run_id': 'original-run', 'response': '已提交'},
        'original-turn', ''), throwsA(isA<MobileApiException>().having((error) => error.errorCode, 'code', 'CHAT_RECEIPT_PENDING')));
    expect(chatReceiptText({'response': '纯文本回复'}, 'text-turn', ''), '纯文本回复');
  });

  for (final mismatch in ['other-turn', 'unknown', 'running', 'contradictory', 'missing-run']) {
    test('does not complete or replay $mismatch receipt', () async {
      if (mismatch == 'other-turn') {
        receipt['turn_id'] = mismatch;
      } else if (mismatch == 'contradictory') {
        receipt['requires_reconciliation'] = true;
      } else if (mismatch == 'missing-run') {
        receipt.remove('run_id');
      } else {
        receipt['status'] = mismatch;
      }
      await expectLater(api.streamChat('写入订单', sessionId: 'session-1',
          idempotencyKey: 'original-turn'), throwsA(isA<MobileApiException>()
          .having((error) => error.errorCode, 'code', 'CHAT_RECEIPT_PENDING')));
      expect(methods, ['POST', 'GET']);
    });
  }
}
