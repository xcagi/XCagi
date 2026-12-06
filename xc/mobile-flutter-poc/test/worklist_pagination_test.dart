import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_repository.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_session_store.dart';
import 'package:xcagi_flutter_poc/src/features/bridge/bridge_screen.dart';
import 'package:xcagi_flutter_poc/src/features/business/business_screens.dart';
import 'package:xcagi_flutter_poc/src/theme/app_theme.dart';

class _PagesApi extends MobileApiClient {
  final requests = <(String, Map<String, String>)>[];
  bool failSecond = false;

  @override
  Future<Map<String, Object?>> getJson(
    String path, {
    Map<String, String> query = const {},
  }) async {
    requests.add((path, query));
    final page = int.parse(query['page']!);
    if (failSecond && page == 2) {
      failSecond = false;
      throw StateError('load failed');
    }
    return {
      'success': true,
      'data': {
        'items': [
          {'id': page, 'name': '项目$page', 'title': '项目$page'}
        ],
        'pagination': {
          'page': page,
          'per_page': 20,
          'total_pages': 2,
          'total': 21
        },
      },
    };
  }
}

class _SwitchingApi extends _PagesApi {
  final accounts = StreamController<MobileSessionData>.broadcast();
  bool switched = false;
  @override
  Stream<MobileSessionData> get sessionChanges async* {
    yield const MobileSessionData(userId: 11);
    yield* accounts.stream;
  }

  @override
  Future<Map<String, Object?>> getJson(
    String path, {
    Map<String, String> query = const {},
  }) async {
    final result = await super.getJson(path, query: query);
    if (switched) {
      return {
        'success': true,
        'data': {
          'items': [
            {'id': 90, 'title': '新账号工单'}
          ],
          'pagination': {'total_pages': 1},
        }
      };
    }
    return result;
  }
}

void main() {
  for (final (title, endpoint, screen) in [
    (
      '客户',
      XcagiMobileEndpoints.customers,
      (MobileRepository r) =>
          BusinessListScreen(kind: BusinessListKind.customers, repository: r)
    ),
    (
      '发货',
      XcagiMobileEndpoints.shipments,
      (MobileRepository r) =>
          BusinessListScreen(kind: BusinessListKind.shipments, repository: r)
    ),
    (
      '工单',
      XcagiMobileEndpoints.serviceBridgeRequests,
      (MobileRepository r) =>
          BridgeScreen(repository: r, requestType: 'billing')
    ),
  ]) {
    testWidgets('$title pages use server metadata and retain filters',
        (tester) async {
      final api = _PagesApi();
      final repository = MobileRepository(client: api);
      addTearDown(api.dispose);
      addTearDown(repository.dispose);
      await tester.pumpWidget(
          MaterialApp(theme: AppTheme.light(), home: screen(repository)));
      await tester.pumpAndSettle();
      expect(find.text('项目1'), findsOneWidget);
      await tester.tap(find.text('下一页'));
      await tester.pumpAndSettle();
      expect(find.text('项目2'), findsOneWidget);
      expect(find.text('项目1'), findsNothing);
      expect(
          tester
              .widget<TextButton>(find.widgetWithText(TextButton, '下一页'))
              .onPressed,
          isNull);
      await tester.tap(find.text('上一页'));
      await tester.pumpAndSettle();
      expect(find.text('项目1'), findsOneWidget);
      expect(api.requests.map((entry) => entry.$1),
          [endpoint, endpoint, endpoint]);
      expect(api.requests.map((entry) => entry.$2), [
        for (final page in [1, 2, 1])
          {
            'page': '$page',
            'per_page': '20',
            if (title == '工单') 'request_type': 'billing'
          },
      ]);
    });
  }

  testWidgets(
      'account switch drops previous page, ticket selection and reply draft',
      (tester) async {
    final api = _SwitchingApi();
    final repo = MobileRepository(client: api);
    addTearDown(api.dispose);
    addTearDown(repo.dispose);
    addTearDown(api.accounts.close);
    await tester.pumpWidget(MaterialApp(
        theme: AppTheme.light(), home: BridgeScreen(repository: repo)));
    await tester.pumpAndSettle();
    await tester.tap(find.text('下一页'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('项目2'));
    await tester.enterText(find.byType(EditableText), '旧账号草稿');
    api.switched = true;
    api.accounts.add(const MobileSessionData(userId: 22));
    await tester.pumpAndSettle();
    expect(find.text('旧账号草稿'), findsNothing);
    expect(find.text('项目2'), findsNothing);
    expect(find.text('新账号工单'), findsOneWidget);
    expect(api.requests.map((r) => r.$2['page']), ['1', '2', '1']);
  });

  testWidgets('failed page retries the same host page', (tester) async {
    final api = _PagesApi()..failSecond = true;
    final repo = MobileRepository(client: api);
    addTearDown(api.dispose);
    addTearDown(repo.dispose);
    await tester.pumpWidget(MaterialApp(
        theme: AppTheme.light(),
        home: BusinessListScreen(
            kind: BusinessListKind.customers, repository: repo)));
    await tester.pumpAndSettle();
    await tester.tap(find.text('下一页'));
    await tester.pumpAndSettle();
    expect(find.text('项目1'), findsNothing);
    await tester.tap(find.text('重试'));
    await tester.pumpAndSettle();
    expect(find.text('项目2'), findsOneWidget);
    expect(api.requests.map((entry) => entry.$2['page']), ['1', '2', '2']);
  });
}
