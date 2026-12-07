import '../api/mobile_api.dart';
import '../api/mobile_models.dart';

/// 一次手动同步的结果；[conflicts] 为 `sync/conflicts` 的 items 原样行。
class MobileSyncResult {
  const MobileSyncResult(
    this.pushed,
    this.pulled,
    this.conflicts, {
    this.conflictTotal,
    this.previewTruncated = false,
  });

  final int pushed;
  final int pulled;
  final List<Map<String, Object?>> conflicts;
  final int? conflictTotal;
  final bool previewTruncated;
  static const _legacyPreviewLimit = 50;

  bool get hasConflicts => (conflictTotal ?? conflicts.length) > 0;
  bool get truncated =>
      previewTruncated ||
      (conflictTotal == null
          ? conflicts.length >= _legacyPreviewLimit
          : conflictTotal! > conflicts.length);

  String get conflictCountText => conflictTotal == null && truncated
      ? '至少 ${conflicts.length}'
      : '${conflictTotal ?? conflicts.length}';
  String get previewNote => truncated ? '仅预览前 ${conflicts.length} 条' : '';

  String get summary => '已同步：推送 $pushed 条，拉取 $pulled 条变更，'
      '${hasConflicts ? '$conflictCountText 条冲突待处理' : '无冲突'}'
      '${truncated ? '（$previewNote）' : ''}';
}

/// Pull the host's delivery page, persist this device's cursor, then confirm receipt.
/// Business writes use their original API. The empty push is only a handshake.
Future<MobileSyncResult> runMobileSync(MobileApiClient api) async {
  final generation = api.authGeneration;
  void requireScope() {
    if (generation != api.authGeneration) {
      throw '同步上下文已变更，请在当前账号重新同步';
    }
  }

  Future<Map<String, Object?>> step(
    String label,
    Future<MobileEnvelope<Map<String, Object?>>> Function() call,
  ) async {
    try {
      requireScope();
      final env = await call();
      requireScope();
      if (env.success) return env.data ?? const {};
      throw env.message.ifEmpty('服务端返回失败');
    } on MobileApiException catch (e) {
      throw '$label失败：${e.message.ifEmpty('HTTP ${e.statusCode}')}';
    } catch (e) {
      throw '$label失败：$e';
    }
  }

  final since = (await api.loadSession(forceReload: true)).syncCursor;
  requireScope();
  await step('检查同步状态', api.syncStatus);
  final push = await step('推送本地变更', () => api.syncPush(const []));
  final pull = await step('拉取同步变更', () => api.syncPull(sinceCursor: since));
  final conflictPage = await step('读取同步冲突', api.syncConflicts);
  final cursor = int.tryParse('${pull['cursor']}');
  if (pull['cursor_scope'] == 'account') {
    if (cursor == null || cursor < 0) {
      throw '拉取同步变更失败：无效的账号游标';
    }
    await api.saveSyncState(syncCursor: cursor, expectedCursor: since, authGeneration: generation);
    final receipt = await step('确认同步进度', () => api.syncAck(cursor));
    final acked = int.tryParse('${receipt['acked']}');
    if (acked == null || acked < cursor) {
      throw '确认同步进度失败：宿主尚未确认本页';
    }
  }
  // Other devices can advance the account receipt beyond this device's page.
  // Only the cursor actually delivered to this device belongs in its session.
  await api.saveSyncState(
    syncCursor: pull['cursor_scope'] == 'account'
        ? null
        : (cursor != null && cursor > since ? cursor : since),
    expectedCursor: pull['cursor_scope'] == 'account' ? cursor : since,
    lastSyncAt: DateTime.now().toIso8601String(),
    authGeneration: generation,
  );
  requireScope();
  final changes = pull['changes'];
  final items = conflictPage['items'];
  final conflicts = [
    if (items is List)
      for (final row in items.whereType<Map>()) row.cast<String, Object?>(),
  ];
  final total = conflictPage['total'];
  return MobileSyncResult(
    int.tryParse('${push['written']}') ?? 0,
    changes is List ? changes.length : 0,
    conflicts,
    conflictTotal: total is int && total >= conflicts.length ? total : null,
    previewTruncated: conflictPage['truncated'] == true,
  );
}
