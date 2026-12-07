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

  test('native task presentation preserves the four host phase facts', () {
    for (final row in [
      ('running', 'withheld', 'verifying'),
      ('pending', 'withheld', 'waiting_verification'),
      ('blocked', 'withheld', 'waiting_verification'),
      ('inconclusive', 'withheld', 'waiting_verification'),
      ('failed', 'withheld', 'verification_failed'),
      ('passed', 'ready', 'waiting_delivery'),
      ('passed', 'pending', 'waiting_delivery'),
      ('passed', 'failed', 'delivery_failed'),
      ('passed', 'delivered', 'completed'),
    ]) {
      final facts = <String, Object?>{
        'execution_status': 'completed',
        'approval_status': 'not_required',
        'verification_status': row.$1,
        'delivery_status': row.$2,
      };
      for (final payload in <Map<String, Object?>>[
        facts,
        {'metadata': {'state_dimensions': facts}},
      ]) {
        final task = MobileTaskSummary.fromJson({'status': 'completed', ...payload});
        expect(task.status, 'completed');
        expect(task.executionStatus, 'completed');
        expect(task.approvalStatus, 'not_required');
        expect(task.verificationStatus, row.$1);
        expect(task.deliveryStatus, row.$2);
        expect(task.presentationStatus, row.$3);
        expect(task.needsApproval, isFalse);
      }
    }
    final facts = {
      'status': 'completed',
      'execution_status': 'completed',
      'verification_status': 'passed',
      'delivery_status': 'ready',
    };
    expect(MobileTaskSummary.fromJson({...facts, 'outcome_uncertain': true}).presentationStatus, 'unknown');
    expect(MobileTaskSummary.fromJson({...facts, 'status': 'cancelled'}).presentationStatus, 'cancelled');
    expect(MobileTaskSummary.fromJson({...facts, 'status': 'paused'}).presentationStatus, 'paused');
    expect(MobileTaskSummary.fromJson({...facts, 'metadata': {
      'state_dimensions': {'verification_status': 'failed', 'delivery_status': 'delivered'},
    }}).presentationStatus, 'waiting_delivery');
    final legacy = MobileTaskSummary.fromJson({'status': 'completed'});
    expect(legacy.executionStatus, 'unknown');
    expect(legacy.verificationStatus, 'unknown');
    expect(legacy.deliveryStatus, 'unknown');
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
          'presence_source': 'relay_poll',
          'device_id': 'mac-1',
          'label': '办公室 Mac',
          'platform': 'macos',
          'online': true,
          'last_seen_at': '2026-11-13T10:00:00',
        },
        {
          'presence_source': 'relay_poll',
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

  test('legacy page heartbeats cannot report an online desktop', () {
    final data = MobileDesktopDeviceListData.fromJson(const {
      'items': [
        {'device_id': 'mac-1', 'label': 'Mac', 'online': true},
      ],
      'online_count': 1,
    });

    expect(data.items, isEmpty);
    expect(data.onlineCount, 0);
    expect(data.activeWebSessionCount, 1);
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
