import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_models.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_repository.dart';

typedef Plan = Map<String, Object?>;

class _PlanApi extends MobileApiClient {
  _PlanApi(this.plan, {this.reject = ''});

  final Plan plan;
  final String reject;
  final calls = <String>[];
  int reads = 0;

  MobileEnvelope<Plan> _response(String operation, [Plan data = const {}]) =>
      MobileEnvelope<Plan>(
        success: operation != reject,
        message: operation == reject ? 'rejected' : '',
        data: data,
        raw: const {},
      );

  @override
  Future<MobileEnvelope<Plan>> selectOnboardingIndustry(String industryId) async =>
      _response('select');

  @override
  Future<MobileEnvelope<Plan>> installHostFoundation({
    String edition = 'generic',
  }) async =>
      _response('host');

  @override
  Future<MobileEnvelope<Plan>> industryBaseline(String industryId) async {
    reads++;
    return _response('baseline', plan);
  }

  @override
  Future<MobileEnvelope<Plan>> installMod({
    required String modId,
    required String industryId,
  }) async {
    calls.add('install:$modId');
    return _response('install:$modId');
  }

  @override
  Future<MobileEnvelope<Plan>> installPrivateMod(String modId) async {
    calls.add('private:$modId');
    return _response('private:$modId');
  }

  @override
  Future<MobileEnvelope<Plan>> installCustomerDeliverySeed({
    required String modId,
    required String industryId,
  }) async {
    calls.add('seed:$modId');
    return _response('seed:$modId');
  }
}

void main() {
  Future<void> check(Plan plan, List<String> calls,
      {String reject = '', bool ready = true}) async {
    final api = _PlanApi({'baseline_ready': ready, ...plan}, reject: reject);
    final repository = MobileRepository(client: api);
    addTearDown(() async {
      await repository.dispose();
      api.dispose();
    });
    if (reject.isNotEmpty) {
      await expectLater(repository.bootstrapIndustry('通用'),
          throwsA(isA<MobileRepositoryException>()));
      expect(api.reads, 1);
    } else {
      expect(await repository.bootstrapIndustry('通用'),
          ready ? '默认 ERP 与行业基础配置已就绪' : '基础能力尚未就绪，请刷新查看剩余项');
      expect(api.reads, 2);
    }
    expect(api.calls, calls);
  }

  for (final status in [
    'pending', 'developing', 'testing', 'awaiting_delivery', 'delivery_failed',
  ]) {
    test('host-deferred $status does not request installation or seed', () async {
      await check({
        'account_custom_mod_ids': ['pending'],
        'missing_account_custom_mod_ids': ['pending'],
        'deferred_account_custom_mod_ids': ['pending'],
        'groups': [
          {'items': [{'mod_id': 'pending', 'delivery_status': status}]},
        ],
        'account_delivery_seed_packages': [],
      }, []);
    });
  }

  test('installed entitlement without a seed is not seeded', () async {
    await check({'account_custom_mod_ids': ['installed']}, []);
  });

  test('mixed plan skips deferred aliases and deduplicates actual seeds', () async {
    await check({
      'missing_account_custom_mod_ids': [
        'legacy', 'runtime-pending', 'delivered', 'delivered',
      ],
      'account_custom_mod_ids': ['legacy', 'delivered'],
      'deferred_account_custom_mod_ids': ['legacy'],
      'groups': [
        {'items': [
          {'mod_id': 'legacy', 'runtime_mod_id': 'runtime-pending'},
          {'mod_id': 'delivered', 'runtime_mod_id': 'runtime-delivered'},
        ]},
      ],
      'account_delivery_seed_packages': [
        {'mod_id': 'runtime-pending'},
        {'mod_id': 'runtime-delivered'},
        {'mod_id': 'runtime-delivered'},
        {'mod_id': ''},
      ],
    }, ['private:delivered', 'seed:runtime-delivered']);
  });

  test('explicit deferred item blocks both legacy and runtime aliases', () async {
    await check({
      'missing_account_custom_mod_ids': ['legacy', 'runtime'],
      'groups': [
        {'items': [
          {'mod_id': 'legacy', 'runtime_mod_id': 'runtime', 'delivery_deferred': true},
        ]},
      ],
      'account_delivery_seed_packages': [{'mod_id': 'runtime'}],
    }, []);
  });

  test('delivered package uses original installation and seed endpoints', () async {
    await check({
      'missing_account_custom_mod_ids': ['delivered'],
      'account_custom_mod_ids': ['delivered'],
      'account_delivery_seed_packages': [{'mod_id': 'delivered'}],
    }, ['install:delivered', 'seed:delivered']);
  });

  test('installation rejection cannot be reported ready', () async {
    await check({
      'missing_account_custom_mod_ids': ['delivered'],
      'account_delivery_seed_packages': [{'mod_id': 'delivered'}],
    }, ['install:delivered'], reject: 'install:delivered');
  });

  test('seed rejection cannot be reported ready', () async {
    await check({
      'account_delivery_seed_packages': [{'mod_id': 'delivered'}],
    }, ['seed:delivered'], reject: 'seed:delivered');
  });

  test('final host readiness remains authoritative', () async {
    await check({}, [], ready: false);
  });
}
