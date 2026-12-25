import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:speech_to_text/speech_recognition_result.dart';
import 'package:speech_to_text/speech_to_text.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_repository.dart';
import 'package:xcagi_flutter_poc/src/features/call/voice_call_screen.dart';
import 'package:xcagi_flutter_poc/src/features/voice/voice_input_sheet.dart';
import 'package:xcagi_flutter_poc/src/models/conversation.dart';
import 'package:xcagi_flutter_poc/src/platform/speech_recognition_support.dart';
import 'package:xcagi_flutter_poc/src/theme/app_theme.dart';

const _conversation = ConversationItem(
  id: 'voice-test',
  type: ConversationType.pinnedAssistant,
  title: '小C',
  subtitle: '',
  timestampText: '',
);

class _VoiceChannels {
  static const speech = MethodChannel('plugin.csdcorp.com/speech_to_text');
  static const tts = MethodChannel('flutter_tts');
  final messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
  final speechCalls = <String>[];
  final ttsCalls = <String>[];
  String? failSpeechMethod;
  bool ready = true;
  bool failTtsStop = false;
  Completer<bool>? delayedInitialization;

  void install() {
    messenger.setMockMethodCallHandler(tts, (call) async {
      ttsCalls.add(call.method);
      if (failTtsStop && call.method == 'stop') {
        throw PlatformException(code: 'service_unavailable');
      }
      return 1;
    });
    messenger.setMockMethodCallHandler(speech, (call) async {
      speechCalls.add(call.method);
      if (call.method == failSpeechMethod) throw MissingPluginException();
      if (call.method == 'initialize') {
        return delayedInitialization?.future ?? ready;
      }
      return call.method == 'listen' ? true : null;
    });
  }

  Future<void> emit(String method, Object value) async {
    await messenger.handlePlatformMessage(
      speech.name,
      const StandardMethodCodec().encodeMethodCall(MethodCall(method, value)),
      (_) {},
    );
  }

  void dispose() {
    messenger.setMockMethodCallHandler(speech, null);
    messenger.setMockMethodCallHandler(tts, null);
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  late _VoiceChannels channels;
  setUp(() {
    channels = _VoiceChannels()..install();
  });
  tearDown(() {
    channels.dispose();
  });

  Future<void> openCall(WidgetTester tester) async {
    final repository = MobileRepository();
    addTearDown(repository.dispose);
    await tester.pumpWidget(MaterialApp(
      theme: AppTheme.light(),
      home: Scaffold(
        body: Builder(builder: (context) {
          return TextButton(
            onPressed: () => Navigator.of(context).push(MaterialPageRoute<void>(
              builder: (_) => VoiceCallScreen(
                conversation: _conversation,
                repository: repository,
                title: '小C',
                speech: SpeechToText.withMethodChannel(),
              ),
            )),
            child: const Text('文字聊天'),
          );
        }),
      ),
    ));
    await tester.tap(find.text('文字聊天'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
  }

  Future<TestGesture> hold(WidgetTester tester, List<String> sent) async {
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: VoiceInputBar(
      onKeyboard: () {}, onResult: sent.add, speech: SpeechToText.withMethodChannel(),
    ))));
    final finger = await tester.startGesture(tester.getCenter(find.text('按住说话')));
    await tester.pump(const Duration(milliseconds: 600));
    await tester.pump();
    return finger;
  }

  testWidgets('voice option starts a call on demand', (tester) async {
    var started = false;
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: Builder(builder: (context) {
      return TextButton(onPressed: () => showCallOptionsSheet(context, onVoice: () => started = true),
          child: const Text('通话'));
    }))));
    await tester.tap(find.text('通话'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('call_option_voice')));
    expect(started, isTrue);
    expect(channels.speechCalls, isEmpty);
  });

  for (final failure in ['initialize', 'unavailable', 'listen']) {
    testWidgets('$failure ends the call with a usable exit', (tester) async {
      channels.failSpeechMethod = failure;
      channels.ready = failure != 'unavailable';
      channels.failTtsStop = true;
      await openCall(tester);
      expect(tester.takeException(), isNull);
      expect(find.text('正在接通…'), findsNothing);
      expect(find.text(speechRecognitionUnavailableMessage), findsOneWidget);
      await tester.tap(find.text('返回文字聊天'));
      await tester.pumpAndSettle();
      expect(find.byType(VoiceCallScreen), findsNothing);
      expect(find.text('文字聊天'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets('native call uses the registered recognizer',
      (tester) async {
    await openCall(tester);
    expect(
        channels.speechCalls, containsAllInOrder(['initialize', 'listen']));
    expect(find.text('正在聆听…'), findsOneWidget);
    expect(find.text('返回文字聊天'), findsNothing);
    await tester.tap(find.byKey(const ValueKey('call_hangup_button')));
    await tester.pumpAndSettle();
    expect(find.byType(VoiceCallScreen), findsNothing);
    expect(tester.takeException(), isNull);
  });

  for (final mode in ['release', 'cancel', 'late', 'interrupt']) {
    testWidgets('hold to speak: $mode', (tester) async {
      final sent = <String>[];
      final finger = await hold(tester, sent);
      expect(find.text('松开发送 · 上滑取消'), findsOneWidget);
      final words = SpeechRecognitionResult.init(
        [const SpeechRecognitionWords('请查看今日订单', null, 1.0)],
        ResultType.finalResult,
      );
      Future<void> result() => channels.emit('textRecognition', jsonEncode(words.toJson()));
      if (mode != 'late') await result();
      expect(sent, isEmpty);
      if (mode == 'cancel') {
        await finger.moveBy(const Offset(0, -90));
        await tester.pump();
        expect(find.text('松开取消'), findsOneWidget);
      }
      if (mode == 'interrupt') {
        await finger.cancel();
      } else {
        await finger.up();
      }
      await tester.pump();
      if (mode == 'late') await result();
      await tester.pumpAndSettle();
      expect(sent, mode == 'cancel' || mode == 'interrupt' ? isEmpty : ['请查看今日订单']);
      expect(find.text('按住说话'), findsOneWidget);
    });
  }

  testWidgets('recognition completing after hangup never starts listening',
      (tester) async {
    final initialized = channels.delayedInitialization = Completer<bool>();
    await openCall(tester);
    await tester.tap(find.byKey(const ValueKey('call_hangup_button')));
    await tester.pumpAndSettle();
    initialized.complete(true);
    await tester.pump();
    expect(channels.speechCalls, isNot(contains('listen')));
    expect(tester.takeException(), isNull);
  });

  testWidgets('permanent recognition errors stop instead of restarting forever',
      (tester) async {
    await openCall(tester);
    final listenCount = channels.speechCalls.where((c) => c == 'listen').length;
    await channels.emit('notifyError',
        jsonEncode({'errorMsg': 'error_permission', 'permanent': true}));
    await tester.pump();
    expect(find.text(speechRecognitionUnavailableMessage), findsOneWidget);
    expect(
        channels.speechCalls.where((c) => c == 'listen').length, listenCount);
    await tester.tap(find.text('返回文字聊天'));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
  });
}
