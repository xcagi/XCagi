import 'dart:async';

import 'package:drift/native.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_models.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_session_store.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_repository.dart';
import 'package:xcagi_flutter_poc/src/data/offline/mobile_offline_store.dart';
import 'package:xcagi_flutter_poc/src/policy/pinned_ids.dart';
import 'package:xcagi_flutter_poc/src/models/conversation.dart';

const _session = MobileSessionData(
  accessToken: 'test-session',
  userId: 1,
  username: 'alice',
  accountKind: 'enterprise',
);

class _StateApi extends MobileApiClient {
  _StateApi() : super(sessionStore: MemoryMobileSessionStore(_session));

  final requested = Completer<void>();
  final reply = Completer<MobileEnvelope<List<Map<String, Object?>>>>();

  @override
  Future<MobileEnvelope<List<Map<String, Object?>>>> conversationStates() {
    requested.complete();
    return reply.future;
  }
}

class _Repository extends MobileRepository {
  _Repository(MobileApiClient api) : super(client: api);

  @override
  Future<MobileOfflineStore?> openOfflineStore({String? expectedScope}) async =>
      null;
}

const _hiddenAssistant = <String, Object?>{
  'conversation_id': PinnedIds.assistant,
  'is_pinned': false,
  'is_followed': false,
  'is_hidden': true,
  'unread_count': 3,
};

class _CacheApi extends MobileApiClient {
  _CacheApi() : super(sessionStore: MemoryMobileSessionStore(_session));

  bool oldServer = false;
  int hideCalls = 0;
  String baseUrl = 'https://first.example';

  @override
  Future<String> resolveSessionBaseUrl() async => baseUrl;
  List<Map<String, Object?>> rows = [_hiddenAssistant];
  Completer<void>? getStarted;
  Completer<void>? releaseGet;

  @override
  Future<MobileEnvelope<List<Map<String, Object?>>>> conversationStates() async {
    getStarted?.complete();
    final prior = [...rows];
    await releaseGet?.future;
    if (oldServer) {
      throw const MobileApiException(statusCode: 404, message: '', body: {});
    }
    return MobileEnvelope(success: true, message: '', raw: const {}, data: prior);
  }

  @override
  Future<MobileEnvelope<Map<String, Object?>>> deleteConversation(String id) async {
    rows = [];
    return MobileEnvelope(success: true, message: '', raw: const {},
        data: {'deleted': true, 'conversation_id': id});
  }

  @override
  Future<MobileEnvelope<Map<String, Object?>>> toggleConversationHidden(String id) async {
    hideCalls++;
    rows = [_hiddenAssistant];
    return const MobileEnvelope(success: true, message: '', raw: {}, data: _hiddenAssistant);
  }
}

class _CacheRepository extends MobileRepository {
  _CacheRepository(MobileApiClient api, this.stores, this.clock) : super(client: api);
  final Map<String, MobileOfflineStore> stores;
  final DateTime Function() clock;
  bool cacheUnavailable = false;

  @override
  Future<MobileOfflineStore?> openOfflineStore({String? expectedScope}) async {
    if (expectedScope == null) return null; // These cases use no message previews.
    if (cacheUnavailable) throw StateError('optional store unavailable');
    return stores.putIfAbsent(expectedScope.split(':').last,
        () => MobileOfflineStore.forExecutor(NativeDatabase.memory(), clock: clock));
  }

  Future<ConversationItem> cachedItem() async =>
      (await loadCachedConversations(adminMode: false, enterpriseMode: false)).single;
  Future<ConversationItem> liveItem() async =>
      (await loadConversations(adminMode: false, enterpriseMode: false)).single;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late _StateApi api;
  late _Repository repository;
  setUp(() {
    api = _StateApi();
    repository = _Repository(api);
  });
  tearDown(() async {
    await repository.dispose();
    api.dispose();
  });

  Future<void> respond(List<Map<String, Object?>> rows) async {
    await api.requested.future;
    api.reply.complete(
      MobileEnvelope(success: true, message: '', raw: const {}, data: rows),
    );
  }

  test('refresh projects preferences only onto existing directory entries',
      () async {
    final loading =
        repository.loadConversations(adminMode: false, enterpriseMode: false);
    await respond([
      {
        'conversation_id': PinnedIds.assistant,
        'is_pinned': false,
        'is_followed': false,
        'is_hidden': true,
        'unread_count': 3,
      },
      {'conversation_id': 'employee:unknown:unknown', 'unread_count': 50},
    ]);
    final item = (await loading).single;
    expect(item.id, PinnedIds.assistant);
    expect(item.isPinned, isFalse);
    expect(item.isFollowed, isFalse);
    expect(item.isHidden, isTrue);
    expect(item.unreadCount, 3);
  });

  test('a deleted preference restores directory defaults on refresh', () async {
    final loading =
        repository.loadConversations(adminMode: false, enterpriseMode: false);
    await respond([]);
    final item = (await loading).single;
    expect(item.isPinned, isTrue);
    expect(item.isHidden, isFalse);
    expect(item.unreadCount, 0);
  });

  test('preferences arriving after an account switch are discarded', () async {
    final loading =
        repository.loadConversations(adminMode: false, enterpriseMode: false);
    final rejected = expectLater(
      loading,
      throwsA(
          isA<MobileApiException>().having((e) => e.statusCode, 'status', 409)),
    );
    await api.requested.future;
    await api.persistLoginSession({
      'access_token': 'other-session',
      'user': {'id': 2, 'username': 'bob'},
    }, fallbackUsername: 'bob', fallbackAccountKind: 'enterprise');
    await respond([]);
    await rejected;
  });

  group('confirmed offline display', () {
    late _CacheApi cacheApi;
    late _CacheRepository repo;
    late Map<String, MobileOfflineStore> stores;
    late DateTime now;
    setUp(() {
      now = DateTime(2026, 12, 1);
      stores = {};
      cacheApi = _CacheApi();
      repo = _CacheRepository(cacheApi, stores, () => now);
    });
    tearDown(() async {
      await repo.dispose();
      cacheApi.dispose();
      for (final store in stores.values) {
        await store.close();
      }
    });

    test('restores last confirmed flags at startup and expires them after the display TTL', () async {
      expect((await repo.cachedItem()).isHidden, isFalse);
      expect((await repo.liveItem()).isHidden, isTrue);
      final restored = await repo.cachedItem();
      expect(restored.isHidden, isTrue);
      expect(restored.isFollowed, isFalse);
      expect(restored.isPinned, isFalse);
      expect(restored.unreadCount, 3);
      cacheApi.oldServer = true;
      expect((await repo.liveItem()).isHidden, isTrue);
      now = now.add(MobileOfflineStore.displayCacheLifetime);
      expect((await repo.cachedItem()).isHidden, isFalse);
    });

    test('an empty confirmed snapshot removes prior settings; older GET cannot undo reset', () async {
      await repo.liveItem();
      cacheApi.rows = [];
      expect((await repo.liveItem()).isHidden, isFalse);
      expect((await repo.cachedItem()).isHidden, isFalse);
      await repo.toggleConversationHidden(PinnedIds.assistant);
      expect((await repo.cachedItem()).isHidden, isTrue);
      cacheApi.getStarted = Completer<void>();
      cacheApi.releaseGet = Completer<void>();
      final older = repo.liveItem();
      await cacheApi.getStarted!.future;
      final resetting = repo.deleteConversation(PinnedIds.assistant);
      cacheApi.releaseGet!.complete();
      await older;
      await resetting;
      final after = await repo.cachedItem();
      expect(after.isHidden, isFalse);
      expect(after.isPinned, isTrue);
      expect(after.unreadCount, 0);
    });

    test('switching host drops a late response and selects a separate cache', () async {
      await repo.liveItem();
      cacheApi.getStarted = Completer<void>();
      cacheApi.releaseGet = Completer<void>();
      final old = repo.liveItem();
      final rejected = expectLater(old, throwsA(isA<MobileApiException>().having(
          (error) => error.statusCode, 'status', 409)));
      await cacheApi.getStarted!.future;
      cacheApi.baseUrl = 'https://second.example';
      cacheApi.releaseGet!.complete();
      await rejected;
      expect((await repo.cachedItem()).isHidden, isFalse);
      cacheApi.baseUrl = 'https://first.example';
      expect((await repo.cachedItem()).isHidden, isTrue);
    });

    test('a second account gets its own cache and a failed cache never retries a host write', () async {
      await repo.liveItem();
      await cacheApi.persistLoginSession({
        'access_token': 'other-session',
        'user': {'id': 2, 'username': 'bob'},
      }, fallbackUsername: 'bob', fallbackAccountKind: 'enterprise');
      expect((await repo.cachedItem()).isHidden, isFalse);
      expect(stores.length, 2);
      repo.cacheUnavailable = true;
      await repo.toggleConversationHidden(PinnedIds.assistant);
      expect(cacheApi.rows.single['is_hidden'], isTrue);
      expect(cacheApi.hideCalls, 1);
    });
  });
}
