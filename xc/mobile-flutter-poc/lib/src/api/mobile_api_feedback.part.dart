part of 'mobile_api.dart';

/// Issued only after the original authorized conversation receipt and run agree.
class MobileTaskFeedbackTarget {
  const MobileTaskFeedbackTarget._(
      this.conversationId,
      this.turnId,
      this.runId,
      this.modId,
      this.baseUrl,
      this.generation,
      this.owner,
      this.acceptsFeedback,
      this.pendingRequestId,
      this.storageScope);
  final String conversationId, turnId, runId, modId, baseUrl, owner;
  final int generation;
  final bool acceptsFeedback;
  final String? pendingRequestId, storageScope;
}

extension MobileOriginalTaskFeedbackApi on MobileApiClient {
  Future<MobileTaskFeedbackTarget?> originalFeedbackTarget(
      String conversationId, String turnId,
      {required String modId,
      String? pendingRunId,
      String? pendingRequestId,
      String? storageScope,
      int? expectedGeneration,
      String? expectedBase}) async {
    final generation = authGeneration;
    final base = await resolveSessionBaseUrl();
    if ((expectedGeneration != null && generation != expectedGeneration) ||
        (expectedBase != null && base != expectedBase)) {
      return null;
    }
    if (conversationId.isEmpty ||
        turnId.isEmpty ||
        (modId.isNotEmpty && !RegExp(r'^[a-zA-Z0-9_-]+$').hasMatch(modId))) {
      return null;
    }
    final history = await _sendJsonRequest(
        method: 'GET',
        path: 'api/conversations/${Uri.encodeComponent(conversationId)}',
        query: {'turn_id': turnId},
        baseUrl: base,
        expectedConnectionBase: base,
        expectedAuthGeneration: generation,
        activeModId: modId);
    if (history['success'] != true ||
        history['id'] != conversationId ||
        history['durable'] != true ||
        history['revision'] is! int ||
        history['mod_id'] != modId) {
      return null;
    }
    final receipt =
        _asObjectMap(history['turn_receipt'] ?? history['active_turn']);
    final runId = receipt['run_id'];
    final recovering = pendingRequestId != null && pendingRequestId.isNotEmpty;
    const active = {'running', 'queued'},
        terminal = {'completed', 'cancelled', 'failed'};
    if (receipt['turn_id'] != turnId ||
        receipt['durable'] != true ||
        receipt['receipt_kind'] != 'run' ||
        receipt['requires_reconciliation'] == true ||
        runId is! String ||
        !RegExp(r'^[\w.:-]{1,256}$').hasMatch(runId) ||
        (recovering && pendingRunId != runId) ||
        !(active.contains(receipt['status']) ||
            recovering && terminal.contains(receipt['status']))) {
      return null;
    }
    final response = await _sendJsonRequest(
        method: 'GET',
        path: 'api/agent/runs/${Uri.encodeComponent(runId)}',
        baseUrl: base,
        expectedConnectionBase: base,
        expectedAuthGeneration: generation,
        activeModId: modId);
    final run = _asObjectMap(response['data']),
        target = _asObjectMap(response['feedback_target']);
    final metadata = _asObjectMap(run['metadata']), owner = run['user_id'];
    final context = _asObjectMap(metadata['runtime_context']);
    if (response['success'] != true ||
        run['run_id'] != runId ||
        owner is! String ||
        owner.isEmpty ||
        (context['parent_run_id'] ?? '') != '' ||
        metadata['subtask_contract'] != null) {
      return null;
    }
    final accepts = active.contains(receipt['status']) &&
        active.contains(run['status']) &&
        target['turn_id'] == turnId &&
        target['session_id'] == conversationId;
    if (!accepts && !(recovering && terminal.contains(run['status']))) {
      return null;
    }
    return MobileTaskFeedbackTarget._(conversationId, turnId, runId, modId,
        base, generation, owner, accepts, pendingRequestId, storageScope);
  }

  Future<String?> readOriginalFeedbackEvent(
      MobileTaskFeedbackTarget target, String requestKey) async {
    if (target.pendingRequestId == null) {
      return null;
    }
    final response = await _sendJsonRequest(
        method: 'GET',
        path: 'api/agent/runs/${Uri.encodeComponent(target.runId)}/events',
        baseUrl: target.baseUrl,
        expectedConnectionBase: target.baseUrl,
        expectedAuthGeneration: target.generation,
        activeModId: target.modId);
    final rows = response['data'];
    if (response['success'] != true || rows is! List) {
      return null;
    }
    final matches = rows
        .map(_asObjectMap)
        .where((e) =>
            e['event_type'] == 'runtime.input_answered' &&
            e['run_id'] == target.runId &&
            e['event_id'] is String &&
            (e['event_id'] as String).isNotEmpty &&
            _asObjectMap(e['data'])['request_key'] == requestKey)
        .toList();
    return matches.length == 1 ? matches.single['event_id'] as String : null;
  }

  Future<String> submitOriginalFeedback(
      MobileTaskFeedbackTarget target, String text, String requestId) async {
    if (!target.acceptsFeedback ||
        (target.pendingRequestId != null &&
            target.pendingRequestId != requestId)) {
      throw const MobileApiException(
          statusCode: 409, message: '请核对原反馈回执', body: {});
    }
    final response = await _sendJsonRequest(
        method: 'POST',
        path: 'api/agent/runs/${Uri.encodeComponent(target.runId)}/resume',
        body: {
          'request_id': requestId,
          'message': text,
          'runtime_context': {'queued_feedback_for_turn': target.turnId}
        },
        baseUrl: target.baseUrl,
        expectedConnectionBase: target.baseUrl,
        expectedAuthGeneration: target.generation,
        activeModId: target.modId,
        expectedStatus: 202);
    final receipt = _asObjectMap(response['feedback_receipt']),
        eventId = receipt['event_id'];
    if (response['success'] != true ||
        _asObjectMap(response['data'])['run_id'] != target.runId ||
        receipt['request_id'] != requestId ||
        eventId is! String ||
        eventId.trim().isEmpty) {
      throw const MobileApiException(
          statusCode: 502, message: '未读到原任务的反馈回执', body: {});
    }
    return eventId;
  }
}
