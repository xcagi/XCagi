import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_session_store.dart';

void main() {
  test('push handoff and offline logout preserve the installation and order each request',
      () async {
    final writable = MemoryMobileSessionStore(const MobileSessionData(
      sessionId: 'session-a',
      accessToken: 'access-a',
      userId: 1,
      username: 'a',
      fcmToken: 'device-token',
    ));
    Future<(HttpServer, MobileApiClient, List<Map<String, dynamic>>)> start() async {
      final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
      final requests = <Map<String, dynamic>>[];
      server.listen((req) async {
        final packet =
            jsonDecode(await utf8.decoder.bind(req).join()) as Map<String, dynamic>;
        requests.add({...packet, 'owner_session': req.headers.value('X-Session-ID')});
        req.response.headers.contentType = ContentType.json;
        req.response.write(jsonEncode({
          'success': true,
          'data': {'registered': packet['binding_enabled']}
        }));
        await req.response.close();
      });
      final http = HttpClient();
      addTearDown(() => http.close(force: true));
      final api = MobileApiClient(
          sessionStore: writable,
          httpClient: http,
          config: MobileApiConfig(baseUrl: 'http://127.0.0.1:${server.port}/'));
      addTearDown(api.dispose);
      return (server, api, requests);
    }

    final (server, first, sent) = await start();
    await first.registerDeviceTokenIfNeeded();
    await first.persistLoginSession({
      'access_token': 'access-b',
      'refresh_token': 'refresh-b',
      'session_id': 'session-b',
      'user': {'id': 2, 'username': 'b'},
    }, fallbackUsername: 'b', fallbackAccountKind: 'enterprise');
    await first.saveFcmToken('rotated-device');
    expect((await writable.load()).fcmToken, 'rotated-device');
    expect(sent.last['push_token'], 'rotated-device');
    final logout = first.clearActiveAuth();
    final readAfterLogout = first.loadSession();
    await logout;
    expect((await readAfterLogout).hasAuth, isFalse);
    expect(sent.map((p) => p['binding_sequence']), [1, 2, 3, 4]);
    expect(sent.map((p) => p['owner_session']),
        ['session-a', 'session-b', 'session-b', 'session-b']);
    expect(sent.map((p) => p['binding_enabled']), [true, true, true, false]);
    final firstProof = sent.first['installation_proof'];
    expect(sent.every((p) => p['installation_proof'] == firstProof), isTrue);
    expect(firstProof, hasLength(43));
    expect((await writable.load()).installationSecret, isNot(firstProof));
    await server.close(force: true);
    final (otherHost, second, next) = await start();
    await second.persistLoginSession({
      'access_token': 'access-b2',
      'refresh_token': 'refresh-b2',
      'session_id': 'session-b2',
      'user': {'id': 2, 'username': 'b'},
    }, fallbackUsername: 'b', fallbackAccountKind: 'enterprise');
    expect(next.single['binding_sequence'], 5);
    expect(next.single['installation_proof'], isNot(firstProof));
    final reconnectPort = otherHost.port;
    await otherHost.close(force: true);
    await second.clearActiveAuth();
    final after = await writable.load();
    expect(after.hasAuth, isFalse);
    expect(after.pushBindingSequence, 6);
    final restored = await HttpServer.bind(InternetAddress.loopbackIPv4, reconnectPort);
    addTearDown(() => restored.close(force: true));
    final received = restored.first.then((req) async {
      final packet = jsonDecode(await utf8.decoder.bind(req).join());
      req.response.headers.contentType = ContentType.json;
      req.response.write(jsonEncode({
        'success': true,
        'data': {'registered': true}
      }));
      await req.response.close();
      return packet;
    });
    await second.persistLoginSession({
      'access_token': 'access-c',
      'session_id': 'session-c',
      'user': {'id': 3, 'username': 'c'},
    }, fallbackUsername: 'c', fallbackAccountKind: 'enterprise');
    final reconnected = await received;
    expect(reconnected['binding_sequence'], 7);
    expect(reconnected['installation_proof'], next.single['installation_proof']);
  });
}
