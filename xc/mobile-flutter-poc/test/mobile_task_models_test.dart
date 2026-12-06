import 'package:flutter_test/flutter_test.dart';

import 'package:xcagi_flutter_poc/src/api/mobile_models.dart';

void main() {
  test('mobile task list parses unified task summary', () {
    final data = MobileTaskListData.fromJson(const {
      'items': [
        {
          'task_id': 'task-1',
          'title': '整理本周考勤',
          'status': 'running',
          'attention_state': 'approval_required',
          'approval_required': true,
          'execution_target': 'desktop:mac-1',
          'progress_percent': 42,
          'workspace_id': 'desktop:mac-1',
          'conversation_id': 'employee:attendance',
          'updated_at': '2026-11-13T10:00:00',
        },
      ],
      'count': 1,
    });

    expect(data.count, 1);
    expect(data.items.single.taskId, 'task-1');
    expect(data.items.single.approvalRequired, isTrue);
    expect(data.items.single.executionTarget, 'desktop:mac-1');
    expect(data.items.single.progressPercent, 42);
  });

  test('native task presentation requires host evidence for an approval', () {
    MobileTaskSummary parse(Map<String, Object?> facts) =>
        MobileTaskSummary.fromJson({'status': 'waiting_user', ...facts});
    expect(parse({}).presentationStatus, 'waiting_user');
    expect(parse({'attention_state': 'input_required'}).presentationStatus, 'waiting_input');
    expect(parse({'approval_required': 'false'}).needsApproval, isFalse);
    for (final evidence in <Map<String, Object?>>[
      {'approval_required': true},
      {'attention_state': 'approval_required'},
      {'approval_status': 'pending'},
      {'metadata': {'state_dimensions': {'approval_status': 'pending'}}},
    ]) {
      expect(parse(evidence).needsApproval, isTrue);
      expect(parse(evidence).presentationStatus, 'waiting_approval');
      final uncertain = parse({...evidence, 'outcome_uncertain': true});
      expect(uncertain.needsApproval, isFalse);
      expect(uncertain.presentationStatus, 'unknown');
    }
    expect(parse({'status': 'unknown', 'approval_required': true}).needsApproval, isFalse);
    expect(parse({'approval_status': 'approved', 'metadata': {
      'state_dimensions': {'approval_status': 'pending'}
    }}).needsApproval, isFalse);
  });

  test('mobile task list tolerates missing fields', () {
    final data = MobileTaskListData.fromJson(const {
      'items': [
        {'task_id': 'task-2'},
      ],
    });

    expect(data.items.single.title, '');
    expect(data.items.single.progressPercent, 0);
    expect(data.count, 1);
  });

  test('mobile desktop device list keeps online state', () {
    final data = MobileDesktopDeviceListData.fromJson(const {
      'items': [
        {
          'device_id': 'mac-1',
          'label': '办公室 Mac',
          'platform': 'macos',
          'online': true,
          'last_seen_at': '2026-11-13T10:00:00',
        },
        {
          'device_id': 'win-1',
          'label': '家里 Windows',
          'online': false,
        },
      ],
      'online_count': 1,
    });

    expect(data.items.length, 2);
    expect(data.onlineCount, 1);
    expect(data.items.first.online, isTrue);
    expect(data.items.last.label, '家里 Windows');
  });

  test('mobile navigation keeps server grouping and desktop requirement', () {
    final item = MobileNavMenuData.fromJson(const {
      'items': [
        {
          'key': 'desktop-tools',
          'name': '电脑工具',
          'path': '/tools',
          'mobile_group': 'computer',
          'requires_desktop': true,
        },
      ],
    }).items.single;

    expect(item.mobileGroup, 'computer');
    expect(item.requiresDesktop, isTrue);
    expect(item.path, '/tools');
  });

  test('legacy and custom navigation default to business without desktop', () {
    for (final group in [null, '', '   ']) {
      final item = MobileNavMenuItem.fromJson({
        'key': 'mod-customer-report',
        'source': 'mod',
        'mobile_group': group,
      });
      expect(item.mobileGroup, 'business');
      expect(item.requiresDesktop, isFalse);
      expect(item.source, 'mod');
    }
  });
}
