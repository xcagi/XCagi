import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/api/mobile_api.dart';
import 'package:xcagi_flutter_poc/src/data/mobile_repository.dart';

class PlanApi extends MobileApiClient {
  PlanApi(this.plan, {this.reject, this.after});
  final Map<String, Object?> plan;
  final Map<String, Object?>? after;
  final String? reject;
  final requests = <String>[];
  int reads = 0;

  @override
  Future<Map<String, Object?>> getJson(String path, {Map<String, String> query = const {}}) async {
    expect(path, XcagiMobileEndpoints.onboardingIndustryBaseline);
    reads++;
    return {'success': true, 'data': reads == 1 ? plan : (after ?? plan)};
  }

  @override
  Future<Map<String, Object?>> postJson(String path, Map<String, Object?> body,
      {Map<String, String> query = const {}, String? baseUrl}) async {
    requests.add('$path ${body["mod_id"] ?? ""}');
    return {'success': path != reject, 'message': '安装被拒绝', 'data': <String, Object?>{}};
  }
}

void main() {
  for (final status in ['production', 'testing', 'acceptance', 'rework', 'partial']) {
    test('pending $status ignores both delivery identifiers and reads back baseline', () async {
      final api = PlanApi({
        'baseline_ready': true,
        'missing_account_custom_mod_ids': ['pending'],
        'deferred_account_custom_mod_ids': ['pending'],
        'account_custom_mod_ids': ['pending', 'installed-without-seed'],
        'account_delivery_seed_packages': [{'mod_id': 'runtime-pending'}],
        'groups': [{'items': [{'mod_id': 'pending', 'runtime_mod_id': 'runtime-pending', 'delivery_status': status}]}],
      });
      final repo = MobileRepository(client: api);
      addTearDown(repo.dispose);
      addTearDown(api.dispose);
      expect(await repo.bootstrapIndustry('通用'), contains('基础配置已就绪'));
      expect(api.reads, 2);
      expect(api.requests.length, 2); // selects industry and installs host
    });
  }

  test('installs delivered private package and seeds its runtime identity once', () async {
    final api = PlanApi({
      'missing_account_custom_mod_ids': ['mine', 'pending'],
      'deferred_account_custom_mod_ids': ['pending'],
      'groups': [{'items': [{'mod_id': 'mine', 'runtime_mod_id': 'runtime-mine'}]}],
      'account_delivery_seed_packages': [{'mod_id': 'runtime-mine'}, {'mod_id': 'runtime-mine'}],
    }, after: {'baseline_ready': true});
    final repo = MobileRepository(client: api);
    addTearDown(repo.dispose);
    addTearDown(api.dispose);
    expect(await repo.bootstrapIndustry('通用'), contains('基础配置已就绪'));
    expect(api.requests.sublist(2), [
      '/api/mod-store/private-mod/update mine',
      '${XcagiMobileEndpoints.installCustomerDeliverySeed} runtime-mine',
    ]);
    expect(api.reads, 2);
  });

  test('denied installation and incomplete readback cannot report readiness', () async {
    final plan = {'missing_account_custom_mod_ids': ['required']};
    final denied = PlanApi(plan, reject: XcagiMobileEndpoints.installMod);
    final first = MobileRepository(client: denied);
    addTearDown(first.dispose);
    addTearDown(denied.dispose);
    await expectLater(first.bootstrapIndustry('通用'), throwsA(isA<MobileRepositoryException>()));
    final unresolved = PlanApi(plan, after: {'baseline_ready': false, 'missing_required_mod_ids': ['required']});
    final second = MobileRepository(client: unresolved);
    addTearDown(second.dispose);
    addTearDown(unresolved.dispose);
    expect(await second.bootstrapIndustry('通用'), contains('尚未就绪'));
    expect(unresolved.reads, 2);
  });
}
