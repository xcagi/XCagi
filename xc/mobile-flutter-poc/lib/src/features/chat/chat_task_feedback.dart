import 'dart:async';

import 'package:flutter/material.dart';
import '../../models/conversation.dart';

class ChatFeedbackAction {
  const ChatFeedbackAction({this.submit, this.readReceipt});
  final Future<void> Function(String message)? submit;
  final Future<bool> Function()? readReceipt;
}

class ChatTaskFeedback extends StatefulWidget {
  const ChatTaskFeedback(
      {super.key, required this.resolve, required this.status});
  final Future<ChatFeedbackAction?> Function() resolve;
  final ChatDeliveryStatus status;

  @override
  State<ChatTaskFeedback> createState() => _ChatTaskFeedbackState();
}

class _ChatTaskFeedbackState extends State<ChatTaskFeedback>
    with WidgetsBindingObserver {
  final _text = TextEditingController();
  ChatFeedbackAction? _action;
  int _revision = 0;
  bool _editing = false, _busy = false;
  String _notice = '';
  Timer? _retryRead;
  bool _foreground = true;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    unawaited(_readTarget());
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _foreground = state == AppLifecycleState.resumed;
    _retryRead?.cancel();
    if (_foreground && !_busy) unawaited(_readTarget());
  }

  @override
  void didUpdateWidget(ChatTaskFeedback oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.status != widget.status && !_busy) {
      _action = null;
      unawaited(_readTarget());
    }
  }

  Future<void> _readTarget() async {
    _retryRead?.cancel();
    final revision = ++_revision;
    ChatFeedbackAction? target;
    try {
      target = await widget.resolve();
    } catch (_) {
      // A failed read cannot establish the original authorized run.
    }
    if (!mounted || revision != _revision) {
      return;
    }
    setState(() {
      _action = target;
      if (target?.submit == null || target?.readReceipt != null) {
        _editing = false;
      }
    });
    if (target == null &&
        _notice.isEmpty &&
        _foreground &&
        const {
          ChatDeliveryStatus.sending,
          ChatDeliveryStatus.queued,
          ChatDeliveryStatus.pending
        }.contains(widget.status)) {
      // The local assistant row may appear before the host commits its run.
      _retryRead = Timer(const Duration(seconds: 5), _readTarget);
    }
  }

  Future<void> _readReceipt() async {
    final read = _action?.readReceipt;
    if (_busy || read == null) {
      return;
    }
    setState(() => _busy = true);
    try {
      final found = await read();
      if (!mounted) {
        return;
      }
      setState(() => _notice = found ? '原任务已收到补充。' : '尚未查到这条补充的回执。');
    } catch (_) {
      if (mounted) setState(() => _notice = '回执暂时无法读取，请稍后重试。');
    } finally {
      if (mounted) {
        await _readTarget();
        if (mounted) setState(() => _busy = false);
      }
    }
  }

  Future<void> _send() async {
    final target = _action?.submit, message = _text.text.trim();
    if (_busy || target == null || message.isEmpty) {
      return;
    }
    final codePoints = message.runes.length;
    if (codePoints > 16000) {
      setState(() => _notice = '补充要求最多 16000 个 Unicode 码点，当前为 $codePoints 个。');
      return;
    }
    setState(() => _busy = true);
    try {
      await target(message);
      if (!mounted) {
        return;
      }
      setState(() {
        _notice = '原任务已收到补充。';
        _editing = false;
        _text.clear();
      });
    } catch (_) {
      if (!mounted) {
        return;
      }
      setState(() => _notice = '未取得反馈回执，可用上次原文重试。');
    } finally {
      if (mounted) {
        await _readTarget();
        if (mounted) setState(() => _busy = false);
      }
    }
  }

  @override
  void dispose() {
    _retryRead?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    _text.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (_action == null && _notice.isEmpty) {
      return const SizedBox.shrink();
    }
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      if (_action?.readReceipt != null && !_editing) ...[
        const Text('上次补充的回执待核对。'),
        TextButton(
            onPressed: _busy ? null : _readReceipt,
            child: const Text('核对补充回执')),
      ],
      if (_action?.submit != null && !_editing)
        TextButton(
            onPressed: _busy ? null : () => setState(() => _editing = true),
            child: Text(_action?.readReceipt == null ? '补充原任务' : '用上次原文重试')),
      if (_action?.submit != null && _editing) ...[
        TextField(
            controller: _text,
            readOnly: _busy,
            minLines: 1,
            maxLines: 3,
            // Validate the intact text in _send using the host's code-point limit.
            decoration: const InputDecoration(
                labelText: '补充要求', helperText: '最多 16000 个 Unicode 码点')),
        Wrap(children: [
          TextButton(
              onPressed: _busy ? null : _send,
              child: Text(_busy ? '提交中…' : '提交补充')),
          TextButton(
              onPressed: _busy ? null : () => setState(() => _editing = false),
              child: const Text('收起')),
        ]),
      ],
      if (_notice.isNotEmpty) Semantics(liveRegion: true, child: Text(_notice)),
    ]);
  }
}
