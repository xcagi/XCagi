import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_models.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_session_store.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_repository.dart';
import 'package:xcagi_flutter_poc/src/data/offline/mobile_offline_store.dart';
import 'package:xcagi_flutter_poc/src/policy/pinned_ids.dart';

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
}
