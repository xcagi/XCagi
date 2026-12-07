import 'dart:async';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:file_selector/file_selector.dart';
import 'package:image_picker/image_picker.dart';
import 'package:wolt_modal_sheet/wolt_modal_sheet.dart';
import '../../api/mobile_api.dart' show MobileApiException, MobileChatAttachment;
import '../../api/mobile_session_store.dart' show MobileSessionData;
import '../../policy/pinned_ids.dart';
import 'package:flutter/services.dart';
import 'package:flutter_chat_ui/flutter_chat_ui.dart' hide ChatMessage;
import 'package:flutter_chat_core/flutter_chat_core.dart';
import 'chat_stream_frame_batcher.dart';
import 'chat_task_feedback.dart';

import '../../api/mobile_models.dart' show MobileMeData;
import '../../data/ai_employee_profile.dart';
import '../../data/mobile_repository.dart';
import '../../data/mobile_repository_scope.dart';
import '../../data/offline/mobile_offline_store.dart';
import '../../models/conversation.dart';
import '../../policy/mobile_error_policy.dart';
import '../../policy/avatar_policy.dart';
import '../../theme/app_theme.dart';
import '../../theme/app_icons.dart';
import '../../theme/message_avatar_layout.dart';
import '../../widgets/app_avatar.dart';
import '../../widgets/we_ui.dart';
import '../call/voice_call_screen.dart';
import '../contacts/employee_profile_screen.dart';
import '../contacts/fixed_partner_profile_screen.dart';
import '../devtools/branch_detail_screen.dart';
import '../devtools/diff_viewer_screen.dart';
import '../devtools/timeline_screen.dart';
import '../voice/voice_input_sheet.dart';
import '../tasks/task_list_screen.dart';

// 按职责拆分为 part 文件：state 状态类分层（helpers/messaging/actions）与各 UI 组件组。
part 'chat_screen_state_helpers.part.dart';
part 'chat_screen_attachments.part.dart';
part 'chat_screen_state_messaging.part.dart';
part 'chat_screen_state_actions.part.dart';
part 'chat_screen_bubble.part.dart';
part 'chat_screen_widgets.part.dart';
part 'chat_screen_composer.part.dart';
part 'chat_screen_employee_tools.part.dart';

// Both account variants use the same canonical life conversation. Do not
// infer the identity from a display name or from a developer employee type.
bool _isCoreAssistantChat(ConversationItem conversation) =>
    conversation.type == ConversationType.pinnedAssistant &&
    conversation.id == PinnedIds.assistant;

class ChatScreen extends StatefulWidget {
  const ChatScreen({
    super.key,
    required this.conversation,
    required this.initialMessages,
    this.repository,
    this.attachmentPicker,
  });

  final ConversationItem conversation;
  final List<ChatMessage> initialMessages;
  final MobileRepository? repository;
  final Future<List<XFile>> Function()? attachmentPicker;

  @override
  State<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends _ChatStateActions
    with WidgetsBindingObserver {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _messages = [...widget.initialMessages];
    _syncFlyerChat();
    _repository = widget.repository ?? MobileRepositoryScope.maybeRead(context);
    _chatGeneration = _repository?.client.authGeneration ?? 0;
    _controller.addListener(_scheduleChatDraftSave);
    _attachmentSessionSubscription = _repository?.client.sessionChanges
        .listen((_) {
      if (_repository?.client.authGeneration != _chatGeneration) {
        _revokeChatView();
      } else {
        unawaited(_checkAttachmentScope());
      }
    });
    unawaited(_restoreChatDraft());
    _employeeRef = _parseEmployeeConversationRef(widget.conversation.id);
    _loadRemoteMessages();
    _loadUserAvatar();
    _loadEmployeeProfile();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    final foreground = state == AppLifecycleState.resumed;
    if (_chatForeground == foreground) return;
    // Paint the last received bytes before hiding the screen; later packets
    // remain fenced by the existing lifecycle/receipt recovery policy.
    if (!foreground && mounted && _activeAssistantId != null) {
      _streamTokenBatcher.flushFor(_activeAssistantId!);
    }
    _chatForeground = foreground;
    _chatEpoch++;
    if (!foreground) {
      _receiptTimer?.cancel();
      _persistChatDraftSnapshot();
      // Stop painting stale stream bytes without cancelling server execution.
      final assistantId = _activeAssistantId;
      if (assistantId != null && mounted) {
        _stopRequested = true;
        setState(() {
          final index = _messages.indexWhere((m) => m.id == assistantId);
          if (index >= 0) {
            _replaceMessage(assistantId, body: _messages[index].body,
                status: ChatDeliveryStatus.pending);
          }
          _sending = false;
          _activeAssistantId = null;
        });
        _syncFlyerChat();
      }
    } else if (!_chatInvalidated) {
      _resumeInflightStarted = false;
      unawaited(_loadRemoteMessages());
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _attachmentSessionSubscription?.cancel();
    _draftTimer?.cancel();
    _receiptTimer?.cancel();
    _persistChatDraftSnapshot();
    _controller.removeListener(_scheduleChatDraftSave);
    _streamTokenBatcher.dispose();
    _flyerChatController.dispose();
    _controller.dispose();
    super.dispose();
  }

  void _openCallOptions() {
    final repository = _repository;
    if (repository == null) {
      _showMessage('通话暂时不可用');
      return;
    }
    showCallOptionsSheet(
      context,
      onVoice: () {
        Navigator.of(context).push(
          MaterialPageRoute<void>(
            builder: (_) => VoiceCallScreen(
              conversation: widget.conversation,
              repository: repository,
              title: _resolvedTitle,
              avatarUrl: _employeeProfile?.avatarUrl,
            ),
          ),
        );
      },
    );
  }

  Widget _buildEmptyChat(BuildContext context) {
    if (!_isCoreAssistantChat(widget.conversation) || _chatInvalidated) {
      return const SizedBox.shrink();
    }
    final colors = AppTheme.colors(context);
    return Center(
      key: const ValueKey('core_assistant_empty'),
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            AppAvatar(
              fallback: chatAvatarFallback(
                conversationId: widget.conversation.id,
                hasEmployeeProfile: false,
              ),
              imageSource: null,
              size: MessageAvatarLayout.emptyStateAvatarSize,
              borderRadius: MessageAvatarLayout.emptyStateAvatarRadius,
              contentDescription: _resolvedTitle,
            ),
            const SizedBox(height: 20),
            Text(
              '有什么需要我做的？',
              textAlign: TextAlign.center,
              style: Theme.of(context).textTheme.titleLarge?.copyWith(
                    color: colors.textPrimary,
                  ),
            ),
          ],
        ),
      ),
    );
  }

  void _openTaskWorkspace() {
    final repository = _repository;
    if (repository == null || !_chatScopeCurrent) return;
    // Reuse the existing session-scoped task/approval/artifact workspace.
    // It owns authorization and performs all reads and writes.
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => TaskListScreen(repository: repository),
      ),
    );
  }

  Widget _buildFlyerTextMessage(
    BuildContext context,
    TextMessage message,
    int index, {
    required bool isSentByMe,
    MessageGroupStatus? groupStatus,
  }) {
    final originalIndex = _messages.indexWhere((item) => item.id == message.id);
    if (originalIndex < 0) return const SizedBox.shrink();
    final original = _messages[originalIndex];
    final isActiveRelay = _sending &&
        _activeAssistantId == original.id &&
        _activeRelayProgress != null;
    final toolCalls = _toolCallsFor(original);
    return MessageBubble(
      message: original,
      conversation: widget.conversation,
      showAvatar: _showAvatarAt(originalIndex),
      userAvatarUrl: _userAvatarSource,
      aiAvatarUrl: _employeeProfile?.avatarUrl,
      aiContentDescription: _resolvedTitle,
      hasEmployeeProfile: _employeeProfile != null,
      relayProgress: isActiveRelay ? _activeRelayProgress : null,
      cancellingRelay: _cancellingRelay,
      onCancelRelay: _cancellingRelay ? null : () => _stopChat(),
      onReply: () => setState(() => _replyTo = original),
      onDelete: () => _deleteMessageAt(originalIndex),
      onResend:
          [ChatDeliveryStatus.failed, ChatDeliveryStatus.pending].contains(original.status) ? () => _readOriginalChatTurn(original) : null,
      feedback: _repository != null && original.role == ChatRole.assistant &&
              original.turnId.isNotEmpty &&
              const {ConversationType.pinnedAssistant, ConversationType.aiTask}.contains(widget.conversation.type)
          ? ChatTaskFeedback(
              key: ValueKey((_chatEpoch, _chatGeneration, widget.conversation.id, original.turnId)),
              status: original.status,
              resolve: () async {
                final repo = _repository;
                final epoch = _chatEpoch;
                if (repo == null || !_chatScopeCurrent) return null;
                final target = await repo.chatFeedbackTarget(widget.conversation, original.turnId,
                    pendingOnly: !_hasPendingTurn(original));
                if (!mounted || !_chatScopeCurrent || epoch != _chatEpoch || target == null) return null;
                return ChatFeedbackAction(
                    submit: target.acceptsFeedback ? (message) => repo.sendChatFeedback(target, message) : null,
                    readReceipt: target.pendingRequestId == null ? null : () => repo.readChatFeedbackReceipt(target),
                  );
              },
            )
          : null,
      toolCalls: toolCalls,
      onShowTimeline:
          toolCalls.isEmpty ? null : () => _openTimelineForMessage(original),
    );
  }

  @override
  Widget build(BuildContext context) {
    final colors = AppTheme.colors(context);
    final activeGitBranches = _activeGitBranches();
    final activeGitBranch = _currentGitBranch(activeGitBranches);
    final coreAssistant = _isCoreAssistantChat(widget.conversation);
    return Scaffold(
      backgroundColor: colors.page,
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            WeTopBar(
              title: _resolvedTitle,
              height: 48,
              showBack: true,
              onBack: () => Navigator.of(context).maybePop(),
              actions: [
                if (coreAssistant && _repository != null)
                  IconButton(
                    onPressed: _chatScopeCurrent ? _openTaskWorkspace : null,
                    icon: const Icon(Icons.work_outline, size: 22),
                    tooltip: '任务工作区',
                    color: colors.textPrimary,
                  ),
                IconButton(
                  onPressed: _openCallOptions,
                  icon: const Icon(AppIcons.video, size: 22),
                  tooltip: '通话',
                  color: colors.textPrimary,
                ),
                IconButton(
                  onPressed: _openProfileOrTools,
                  icon: const Icon(AppIcons.more, size: 22),
                  tooltip: '更多',
                  color: colors.textPrimary,
                ),
              ],
            ),
            Expanded(
              child: Chat(
                chatController: _flyerChatController,
                currentUserId: _flyerMeId,
                resolveUser: _resolveFlyerUser,
                backgroundColor: Colors.transparent,
                // 发送仍走现有链路：输入区由外层 Column 提供。
                onMessageSend: (_) {},
                builders: Builders(
                  textMessageBuilder: _buildFlyerTextMessage,
                  emptyChatListBuilder: _buildEmptyChat,
                  // 与微信/Telegram 一致：消息从底部向上生长。
                  chatAnimatedListBuilder: (context, itemBuilder) =>
                      ChatAnimatedList(
                          itemBuilder: itemBuilder, reversed: true),
                  // 输入区由外层 Column 提供，Chat 只负责消息列表。
                  composerBuilder: (context) => const SizedBox.shrink(),
                ),
              ),
            ),
            if (_chatInvalidated)
              const Padding(
                padding: EdgeInsets.symmetric(horizontal: 16, vertical: 8),
                child: Text('账号已切换，请返回后重新打开此会话。'),
              ),
            _Composer(
              coreAssistant: coreAssistant,
              controller: _controller,
              onSend:
                  _chatInvalidated || _uploading || _failedAttachments.isNotEmpty
                       ? () {} : _send,
              onStop: _stopChat,
              busy: _sending,
              topContent: _composerTopContent(
                activeGitBranches,
                activeGitBranch,
              ),
              showTools: _showToolPanel,
              onToggleTools: _openTools,
              onVoice: _startVoiceInput,
            ),
          ],
        ),
      ),
    );
  }
}
