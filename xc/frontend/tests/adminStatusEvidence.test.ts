import { expect, it } from 'vitest'
import { buildDutyRosterRows } from '../../admin-console/src/utils/dutyRosterEmployeeList'

it('does not infer all planned employees installed from one aggregate installation', () => {
  const rows = buildDutyRosterRows({ planned_employee_ids: ['test-a', 'test-b'],
    registered_employee_ids: ['test-a', 'test-b'], local_employee_pack_ids: ['test-a'], planned_local_installed_count: 1 })
  expect(rows.find(r => r.pkgId === 'test-a')?.status).toBe('installed')
  expect(rows.find(r => r.pkgId === 'test-b')?.status).toBe('registered')
  expect(buildDutyRosterRows({ planned_employee_ids: ['test-a'], planned_local_installed_count: 1 })
    .find(r => r.pkgId === 'test-a')?.status).toBe('planned')
})
