import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:speech_to_text/speech_to_text.dart';

import '../../platform/android_record_audio_permission.dart';
import '../../platform/speech_recognition_support.dart';

class VoiceInputBar extends StatefulWidget {
  const VoiceInputBar(
      {super.key,
      this.speech,
      this.review = false,
      required this.onKeyboard,
      required this.onResult});
  final bool review;
  final SpeechToText? speech;
  final VoidCallback onKeyboard;
  final ValueChanged<String> onResult;

  @override
  State<VoiceInputBar> createState() => _VoiceInputBarState();
}

class _VoiceInputBarState extends State<VoiceInputBar>
    with WidgetsBindingObserver {
  Object? _session;
  late final speech = widget.speech ?? SpeechToText();
  Timer? _deadline;
  bool _cancel = false, _released = false, _ready = false;
  String _words = '';

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed && _session != null) _reset();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _clear();
    super.dispose();
  }

  void _clear() {
    _deadline?.cancel();
    _session = null;
    if (_ready) {
      speech.errorListener = null;
      unawaited(speech.cancel().catchError((_) {}));
    }
    _ready = _released = _cancel = false;
    _words = '';
  }

  void _reset([String? message]) {
    setState(_clear);
    if (message != null) {
      ScaffoldMessenger.of(context)
        ..hideCurrentSnackBar()
        ..showSnackBar(SnackBar(
            content: Text(message), duration: const Duration(seconds: 2)));
    }
  }

  Future<void> _start(LongPressStartDetails details) async {
    if (_session != null) return;
    final token = Object();
    setState(() => _session = token);
    try {
      final granted =
          await const AndroidRecordAudioPermission().ensureGranted();
      if (_session != token) return;
      if (!granted) return _reset('请允许麦克风权限后再按住说话');
      final available = await speech.initialize();
      if (_session != token) return;
      if (!available) return _reset(speechRecognitionUnavailableMessage);
      speech.statusListener = null;
      speech.errorListener = (error) {
        if (_session == token) {
          _reset(error.errorMsg.contains('no_match')
              ? '没听清，请再试一次'
              : speechRecognitionUnavailableMessage);
        }
      };
      setState(() => _ready = true);
      HapticFeedback.lightImpact();
      await speech.listen(
        listenOptions: SpeechListenOptions(listenMode: ListenMode.dictation),
        onResult: (result) {
          if (_session != token || !result.finalResult) return;
          _words = result.recognizedWords.trim();
          if (_released) _finish();
        },
      );
    } catch (_) {
      if (_session == token) _reset(speechRecognitionUnavailableMessage);
    }
  }

  void _finish() {
    final text = _words;
    if (text.isEmpty) return _reset('没听清，请再试一次');
    _reset();
    if (ModalRoute.isCurrentOf(context) == true) widget.onResult(text);
  }

  Future<void> _end(LongPressEndDetails details) async {
    final token = _session;
    if (token == null || _released) return;
    if (!_ready || _cancel || details.globalPosition.dy < _origin - 60) {
      return _reset();
    }
    setState(() => _released = true);
    if (_words.isNotEmpty) return _finish();
    _deadline = Timer(const Duration(seconds: 4), () => _reset('没听清，请再试一次'));
    try {
      await speech.stop();
    } catch (_) {
      if (_session == token) _reset(speechRecognitionUnavailableMessage);
    }
  }

  double _origin = 0;

  @override
  Widget build(BuildContext context) {
    final colors = Theme.of(context).colorScheme;
    final active = _session != null;
    final label = !active
        ? '按住说话'
        : _released
            ? '正在识别…'
            : _cancel
                ? '松开取消'
                : !_ready
                    ? '正在准备…'
                    : widget.review
                        ? '松开转文字 · 上滑取消'
                        : '松开发送 · 上滑取消';
    return SafeArea(
        top: false,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(6, 8, 16, 8),
          child: Row(children: [
            IconButton(
                tooltip: '键盘输入',
                onPressed: active ? null : widget.onKeyboard,
                icon: const Icon(Icons.keyboard_outlined)),
            Expanded(
                child: GestureDetector(
              behavior: HitTestBehavior.opaque,
              onLongPressStart: (d) {
                _origin = d.globalPosition.dy;
                _start(d);
              },
              onLongPressMoveUpdate: (d) {
                final cancel = d.offsetFromOrigin.dy < -60;
                if (active && !_released && cancel != _cancel) {
                  HapticFeedback.selectionClick();
                  setState(() => _cancel = cancel);
                }
              },
              onLongPressCancel: () {
                if (_session != null && !_released) _reset();
              },
              onLongPressEnd: _end,
              child: AnimatedContainer(
                duration: const Duration(milliseconds: 120),
                height: 48,
                alignment: Alignment.center,
                decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(24),
                    color: _cancel
                        ? colors.error
                        : active
                            ? colors.primary
                            : colors.surfaceContainerHighest),
                child: Text(label,
                    style: TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w600,
                        color: _cancel
                            ? colors.onError
                            : active
                                ? colors.onPrimary
                                : colors.onSurface)),
              ),
            )),
          ]),
        ));
  }
}
