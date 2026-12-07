import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:xcagi_flutter_poc/src/data/duty_roster_ssot.dart';
import 'package:xcagi_flutter_poc/src/models/conversation.dart';

void main() {
  test('historical conversation fixtures stay outside production lib', () {
    for (final name in [
      'demo_data.dart',
      'ai_group_snapshot.dart',
      'ai_group_snapshot_depts1.part.dart',
      'ai_group_snapshot_depts2.part.dart',
    ]) {
      expect(File('lib/src/data/$name').existsSync(), isFalse, reason: name);
      expect(File('test/fixtures/$name').existsSync(), isTrue, reason: name);
    }
    for (final file
        in Directory('lib').listSync(recursive: true).whereType<File>()) {
      if (!file.path.endsWith('.dart')) continue;
      final source = file.readAsStringSync();
      expect(source, isNot(contains('demoConversations')), reason: file.path);
      expect(source, isNot(contains('liveAiGroupSnapshot')), reason: file.path);
    }
  });

  test('admin duty roster fallback keeps Flutter employee count', () {
    final employeeItems = adminDutyRosterConversationItems()
        .where((item) => item.type == ConversationType.aiTask)
        .toList(growable: false);

    final source =
        jsonDecode(File('../config/duty_roster.json').readAsStringSync())
            as Map<String, dynamic>;
    final professions =
        source['management_professions'] as Map<String, dynamic>;
    final activeIds = professions.values
        .expand((ids) => (ids as List).cast<String>())
        .toSet();
    final retiredIds = (source['retired_employee_ids'] as List).cast<String>();
    final skillOwners =
        source['management_skill_owners'] as Map<String, dynamic>;

    expect(activeIds, hasLength(12));
    expect(plannedAdminEmployeeCount, activeIds.length);
    expect(
      adminDutyRosterEmployees.map((employee) => employee.id).toSet(),
      activeIds,
    );
    expect(employeeItems.map((item) => item.id).toSet(), {
      for (final id in activeIds) 'employee:$adminDutyModId:$id',
    });
    expect(
      activeIds,
      containsAll([
        'user-customer-service-officer',
        'ecosystem-partner-onboard-officer',
      ]),
    );
    expect(activeIds.intersection(retiredIds.toSet()), isEmpty);
    expect(retiredIds, contains('seo-sitemap-curator'));
    expect(skillOwners['seo-sitemap-curator'], 'site-content-editor');
    expect(adminDutyRosterEmployees, hasLength(plannedAdminEmployeeCount));
    expect(employeeItems, hasLength(plannedAdminEmployeeCount));
    expect(
      adminDutyRosterEmployees.map((employee) => employee.id),
      contains('top-architect'),
    );
    expect(
      adminDutyRosterEmployees.map((employee) => employee.label),
      contains('顶级架构师员工'),
    );
  });
}
