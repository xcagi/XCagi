part of 'chat_screen.dart';

// 消息气泡与内嵌 mini timeline 组件。
String _formatBubbleTimeText(String rawText) {
  final raw = rawText.trim();
  if (raw.isEmpty) return '';

  DateTime? parsed;
  final numeric = int.tryParse(raw);
  if (numeric != null && numeric > 0) {
    final millis = numeric <= 9999999999 ? numeric * 1000 : numeric;
    parsed = DateTime.fromMillisecondsSinceEpoch(millis);
  } else {
    parsed = DateTime.tryParse(raw)?.toLocal();
  }
  if (parsed == null) return raw;

  final now = DateTime.now();
  final sameDay = now.year == parsed.year &&
      now.month == parsed.month &&
      now.day == parsed.day;
  final hour = parsed.hour.toString().padLeft(2, '0');
  final minute = parsed.minute.toString().padLeft(2, '0');
  if (sameDay) return '$hour:$minute';
  return '${parsed.month}/${parsed.day} $hour:$minute';
}

// Long model answers use the existing native text widgets; only fenced code
// receives a scrollable monospace surface, never an HTML or WebView renderer.
class _ChatRichBody extends StatelessWidget {
  const _ChatRichBody({
    required this.text,
    required this.style,
    required this.codeBackground,
    this.formatProse = false,
  });

  final String text;
  final TextStyle style;
  final Color codeBackground;
  final bool formatProse;

  static final RegExp _fencedCode = RegExp(r'```[^\r\n`]*\r?\n([\s\S]*?)```');

  Widget _prose(BuildContext context, String value) {
    if (!formatProse) return Text(value, style: style);
    return MarkdownBody(
      data: value, softLineBreak: true, fitContent: true,
      imageBuilder: (_, title, alt) => Text(alt ?? title ?? '', style: style),
      styleSheet: MarkdownStyleSheet.fromTheme(Theme.of(context)).copyWith(
        p: style, strong: style.copyWith(fontWeight: FontWeight.w600),
        h1: style.copyWith(fontSize: 20, fontWeight: FontWeight.w700),
        h2: style.copyWith(fontSize: 18, fontWeight: FontWeight.w600),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final matches = _fencedCode.allMatches(text).toList();
    if (matches.isEmpty) return _prose(context, text);

    final blocks = <Widget>[];
    var cursor = 0;
    for (final match in matches) {
      if (match.start > cursor) {
        blocks.add(_prose(context, text.substring(cursor, match.start)));
      }
      final source = match.group(1) ?? '';
      blocks.add(
        Container(
          constraints: BoxConstraints(
            maxWidth: min(520.0, MediaQuery.sizeOf(context).width * 0.76),
          ),
          margin: const EdgeInsets.symmetric(vertical: 6),
          padding: const EdgeInsets.all(XcagiSpacing.md),
          decoration: BoxDecoration(
            color: codeBackground,
            borderRadius: BorderRadius.circular(XcagiShapeTokens.medium),
          ),
          child: SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: SelectableText(
              source,
              style: style.copyWith(
                fontFamily: 'monospace',
                fontSize: 13,
                height: 1.5,
              ),
            ),
          ),
        ),
      );
      cursor = match.end;
    }
    if (cursor < text.length) {
      blocks.add(_prose(context, text.substring(cursor)));
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: blocks,
    );
  }
}

// Interpolate only newly received text. Never replay history or delay the final receipt.
class _LiveReply extends StatelessWidget {
  const _LiveReply({required this.text, required this.style});
  final String text;
  final TextStyle style;

  @override
  Widget build(BuildContext context) {
    if (text.isEmpty) return Text('正在发送…', style: style);
    final length = text.length;
    if (length < 12 || length > 16384 || MediaQuery.disableAnimationsOf(context)) {
      return Text(text, style: style);
    }
    final units = text.characters;
    final end = units.length;
    return TweenAnimationBuilder<int>(
      tween: IntTween(begin: min(end, 6), end: end),
      duration: const Duration(milliseconds: 240),
      builder: (_, value, child) {
        final count = max(value, end - 120);
        return Text(count >= end ? text : units.take(count).toString(), style: style);
      },
    );
  }
}

class MessageBubble extends StatelessWidget {
  const MessageBubble({
    super.key,
    required this.message,
    required this.conversation,
    required this.showAvatar,
    required this.userAvatarUrl,
    required this.aiAvatarUrl,
    required this.aiContentDescription,
    required this.hasEmployeeProfile,
    required this.onReply,
    required this.onDelete,
    this.onResend,
    this.observing = false,
    this.feedback,
    this.relayProgress,
    this.cancellingRelay = false,
    this.onCancelRelay,
    this.toolCalls = const <Map<String, Object?>>[],
    this.onShowTimeline,
    this.onOpenOriginalTask,
  });

  final ChatMessage message;
  final bool observing;
  final Widget? feedback;
  final ConversationItem conversation;
  final bool showAvatar;
  final String userAvatarUrl;
  final String? aiAvatarUrl;
  final String aiContentDescription;
  final bool hasEmployeeProfile;
  final VoidCallback onReply;
  final VoidCallback onDelete;
  final VoidCallback? onResend;
  final RelayTaskProgress? relayProgress;
  final bool cancellingRelay;
  final VoidCallback? onCancelRelay;
  final List<Map<String, Object?>> toolCalls;
  final VoidCallback? onShowTimeline;
  final VoidCallback? onOpenOriginalTask;

  @override
  Widget build(BuildContext context) {
    final colors = AppTheme.colors(context);
    if (message.role == ChatRole.system) {
      return Padding(
        padding: const EdgeInsets.symmetric(vertical: 8),
        child: Center(
          child: Text(
            message.body,
            style: TextStyle(color: colors.textSecondary, fontSize: 12),
          ),
        ),
      );
    }

    final isUser = message.role == ChatRole.user;
    final core = conversation.type == ConversationType.pinnedAssistant;
    final openReply = !isUser && core;
    final fallback = isUser
        ? AppAvatarFallback.user
        : chatAvatarFallback(
            conversationId: conversation.id,
            hasEmployeeProfile: hasEmployeeProfile,
          );
    final fixedAssistantAvatar = conversation.type.usesPinnedAvatar;
    final avatar = AppAvatar(
      imageSource: isUser
          ? userAvatarUrl
          : fixedAssistantAvatar
              ? null
              : aiAvatarUrl,
      fallback: fallback,
      size: MessageAvatarLayout.bubbleAvatarSize,
      borderRadius: MessageAvatarLayout.bubbleAvatarRadius,
      contentDescription: isUser ? '我' : aiContentDescription,
    );
    final bubbleColor = isUser
        ? core ? colors.brandContainer : colors.chatUserBubble
        : openReply
            ? Colors.transparent
            : colors.surface;
    final textColor = isUser && !core ? colors.chatUserBubbleText : colors.textPrimary;
    final bodyStyle = TextStyle(color: textColor, fontSize: core ? 16 : 15, height: 1.6, letterSpacing: 0);
    final visibleBody = message.status == ChatDeliveryStatus.sending
        ? '${message.body}\u200B▌'
        : message.body;
    final quote = message.quote?.trim() ?? '';
    final timeText = _formatBubbleTimeText(message.timeText);
    final completed = openReply && message.status == ChatDeliveryStatus.sent && message.body.isNotEmpty;
    final needsReceipt = !observing && !message.terminalFailure &&
        (message.status == ChatDeliveryStatus.pending || message.status == ChatDeliveryStatus.failed);
    final avatarSlot = SizedBox(
      width: MessageAvatarLayout.bubbleAvatarReservedWidth,
      child: showAvatar ? Align(alignment: isUser ? Alignment.centerRight : Alignment.centerLeft, child: avatar) : null,
    );

    return Padding(
      padding: EdgeInsets.only(
        top: showAvatar
            ? MessageAvatarLayout.bubbleTopPaddingWithAvatar
            : MessageAvatarLayout.bubbleTopPaddingWithoutAvatar,
        bottom: MessageAvatarLayout.bubbleTopPaddingWithoutAvatar,
        left: core ? 6 : 0,
        right: core ? 6 : 0,
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisAlignment:
            isUser ? MainAxisAlignment.end : MainAxisAlignment.start,
        children: [
          if (!core && !isUser) avatarSlot,
          Flexible(
            child: Column(
              crossAxisAlignment:
                  isUser ? CrossAxisAlignment.end : CrossAxisAlignment.start,
              children: [
                _MessageActionMenu(
                  text: message.body,
                  onReply: onReply,
                  onDelete: onDelete,
                  child: ConstrainedBox(
                    constraints: BoxConstraints(
                      maxWidth: min(
                        isUser ? 420.0 : 620.0,
                        MediaQuery.sizeOf(context).width * (isUser ? 0.84 : 0.92),
                      ),
                    ),
                    child: Material(
                      key: ValueKey('chat_bubble_${message.id}'),
                      color: bubbleColor,
                      elevation: 0,
                      borderRadius: BorderRadius.only(
                        topLeft: Radius.circular(isUser ? XcagiShapeTokens.large : XcagiShapeTokens.small),
                        topRight: Radius.circular(isUser ? XcagiShapeTokens.small : XcagiShapeTokens.large),
                        bottomLeft: const Radius.circular(XcagiShapeTokens.large),
                        bottomRight: const Radius.circular(XcagiShapeTokens.large),
                      ),
                      child: Padding(
                        padding: EdgeInsets.symmetric(
                          horizontal: openReply ? 0 : XcagiSpacing.md,
                          vertical: openReply ? XcagiSpacing.sm : XcagiSpacing.md,
                        ),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            if (quote.isNotEmpty) ...[
                              Container(
                                constraints: const BoxConstraints(
                                  maxWidth: 236,
                                ),
                                padding: const EdgeInsets.symmetric(
                                  horizontal: 8,
                                  vertical: 6,
                                ),
                                decoration: BoxDecoration(
                                  color: textColor.withValues(alpha: 0.06),
                                  borderRadius: BorderRadius.circular(6),
                                ),
                                child: Text(
                                  quote,
                                  maxLines: 2,
                                  overflow: TextOverflow.ellipsis,
                                  style: TextStyle(
                                    color: textColor.withValues(alpha: 0.8),
                                    fontSize: 12,
                                    height: 1.33,
                                    letterSpacing: 0,
                                  ),
                                ),
                              ),
                              const SizedBox(height: 6),
                            ],
                            if (relayProgress != null) ...[
                              _RelayProgressCard(
                                progress: relayProgress!,
                                cancelling: cancellingRelay,
                                onCancel: onCancelRelay,
                              ),
                              const SizedBox(height: 8),
                            ],
                            if (openReply && (observing || message.status == ChatDeliveryStatus.sending))
                              _LiveReply(text: message.body, style: bodyStyle)
                            else if (message.status == ChatDeliveryStatus.sending && message.body.length > 16384)
                              Text(visibleBody, style: bodyStyle)
                            else
                              _ChatRichBody(
                                text: visibleBody,
                                formatProse: openReply && message.status != ChatDeliveryStatus.sending && message.body.length <= 32768,
                                codeBackground: colors.surfaceHigh,
                                style: bodyStyle,
                              ),
                            if (toolCalls.isNotEmpty &&
                                onShowTimeline != null) ...[
                              const SizedBox(height: 10),
                              if (openReply)
                                TextButton.icon(
                                  onPressed: onShowTimeline,
                                  icon: const Icon(Icons.timeline, size: 18),
                                  label: const Text('查看执行记录'),
                                )
                              else
                                _MiniTimeline(
                                  calls: toolCalls,
                                  onTap: onShowTimeline!,
                                ),
                            ],
                          ],
                        ),
                      ),
                    ),
                  ),
                ),
                if (!observing && (completed || onOpenOriginalTask != null))
                  Wrap(crossAxisAlignment: WrapCrossAlignment.center, children: [
                    if (completed) ...[
                      IconButton(
                        tooltip: '复制回复',
                        onPressed: () => _copyChatText(context, message.body),
                        icon: Icon(AppIcons.copy, size: 18, color: colors.textSecondary),
                      ),
                      IconButton(
                        tooltip: '引用回复', onPressed: onReply,
                        icon: Icon(Icons.reply_rounded, size: 21, color: colors.textSecondary),
                      ),
                    ],
                    if (onOpenOriginalTask != null)
                      TextButton.icon(onPressed: onOpenOriginalTask,
                          icon: const Icon(Icons.assignment_outlined, size: 18),
                          label: const Text('核对关联任务')),
                  ]),
                if (feedback != null) feedback!,
                if (needsReceipt)
                  Wrap(spacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: [
                    Semantics(
                      liveRegion: true,
                      excludeSemantics: true,
                      label: '原任务回执未核实，请先核对真实状态，不要重复提交',
                      child: Text(
                        message.status == ChatDeliveryStatus.pending ? '结果待核对' : '结果未确认',
                        style: TextStyle(color: colors.danger, fontSize: 12, fontWeight: FontWeight.w500),
                      ),
                    ),
                    if (onResend != null)
                      TextButton(
                        onPressed: onResend,
                        style: TextButton.styleFrom(minimumSize: const Size(48, 44)),
                        child: const Text('核对结果'),
                      ),
                  ])
                else if (!core && message.status != ChatDeliveryStatus.sending && timeText.isNotEmpty)
                  Padding(
                    padding: const EdgeInsets.only(top: 3, left: 4, right: 4),
                    child: Text(timeText, style: TextStyle(color: colors.textSecondary,
                        fontSize: 11, height: 1.27, fontWeight: FontWeight.w500)),
                  ),
              ],
            ),
          ),
          if (!core && isUser) avatarSlot,
        ],
      ),
    );
  }
}

/// Assistant 气泡底部嵌入的 dev-loop mini timeline：4 图标水平排列 + 连接线，
/// 点击跳转 TimelineScreen 查看完整调用详情。
class _MiniTimeline extends StatelessWidget {
  const _MiniTimeline({required this.calls, required this.onTap});

  final List<Map<String, Object?>> calls;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final colors = AppTheme.colors(context);
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
        decoration: BoxDecoration(
          color: colors.surfaceHigh.withValues(alpha: 0.5),
          borderRadius: BorderRadius.circular(8),
          border: Border.all(color: colors.divider.withValues(alpha: 0.6), width: 0.5),
        ),
        child: Row(children: [
          Text('闭环', style: TextStyle(color: colors.textSecondary, fontSize: 10,
              fontWeight: FontWeight.w600, letterSpacing: 0.5)),
          const SizedBox(width: 8),
          Expanded(child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            for (final (index, call) in calls.indexed) ...[
              _node(call, colors),
              if (index + 1 < calls.length) Expanded(child: Padding(
                padding: const EdgeInsets.only(top: 10.5, left: 2, right: 2),
                child: Divider(height: 1, thickness: 1, color: call['success'] == false
                    ? colors.divider.withValues(alpha: 0.7) : colors.success.withValues(alpha: 0.5)),
              )),
            ],
          ])),
          const SizedBox(width: 6),
          Icon(Icons.chevron_right, size: 14, color: colors.textTertiary),
        ]),
      ),
    );
  }

  Widget _node(Map<String, Object?> call, XcagiThemeColors colors) {
    final color = call['success'] == false ? colors.danger : colors.success;
    final icon = switch (call['icon']) {
      'branch' => Icons.call_split,
      'check' => Icons.check_circle_outline,
      'upload' => Icons.cloud_upload_outlined,
      _ => Icons.terminal,
    };
    return SizedBox(width: 22, child: Column(mainAxisSize: MainAxisSize.min, children: [
      CircleAvatar(radius: 11, backgroundColor: color.withValues(alpha: 0.12),
          child: Icon(icon, size: 13, color: color)),
      const SizedBox(height: 3),
      Text(_shortLabel(call['label'] as String? ?? ''), maxLines: 1,
          overflow: TextOverflow.ellipsis, textAlign: TextAlign.center,
          style: TextStyle(color: colors.textSecondary, fontSize: 9, height: 1,
              fontWeight: FontWeight.w500, letterSpacing: 0)),
    ]));
  }

  String _shortLabel(String raw) {
    if (raw.isEmpty) return raw;
    if (raw.startsWith('创建分支')) return '分支';
    if (raw.startsWith('验证')) return '验证';
    if (raw.startsWith('推送')) return '推送';
    if (raw.contains('CLI')) return 'CLI';
    if (raw.contains('执行')) return '执行';
    if (raw.length <= 2) return raw;
    return raw.substring(0, 2);
  }
}
