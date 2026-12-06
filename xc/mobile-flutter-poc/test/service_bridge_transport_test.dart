import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_session_store.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_repository.dart';

void main() {
  test('a bridge read or reply with a missing record sends one request', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final requests = <String>[];
    server.listen((request) async {
      requests.add('${request.method} ${request.uri.path}');
      await request.drain<void>();
      request.response
        ..statusCode = HttpStatus.notFound
        ..headers.contentType = ContentType.json
        ..write('{"success":false,"message":"工单不存在"}');
      await request.response.close();
    });
    final http = HttpClient();
    final api = MobileApiClient(
      config: MobileApiConfig(baseUrl: 'http://127.0.0.1:${server.port}/'),
      sessionStore: MemoryMobileSessionStore(),
      httpClient: http,
    );
    final repository = MobileRepository(client: api);
    try {
      final missing = throwsA(isA<MobileApiException>()
          .having((error) => error.statusCode, 'statusCode', 404));
      await expectLater(repository.loadBridgeRequests(), missing);
      await expectLater(repository.respondBridgeRequest(id: 42, response: '已核对'), missing);
      expect(requests, [
        'GET /${XcagiMobileEndpoints.serviceBridgeRequests}',
        'PUT /${XcagiMobileEndpoints.serviceBridgeRespond(42)}',
      ]);
    } finally {
      await repository.dispose();
      api.dispose();
      http.close(force: true);
      await server.close(force: true);
    }
  });
}
