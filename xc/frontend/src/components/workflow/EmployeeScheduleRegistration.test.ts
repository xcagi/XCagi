import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import EmployeeScheduleRegistration from './EmployeeScheduleRegistration.vue'
import market from '@/api/xcmaxMarketProxy'

vi.mock('@/api/xcmaxMarketProxy', () => ({
  default: { localEmployeeCronJobs: vi.fn(), localSetEmployeeCronRegistration: vi.fn() },
}))

describe('employee schedule window', () => {
  it('shows the authoritative status and edits the selected employee without running work', async () => {
    const job = { job_id: 'daily', employee_id: 'mine', task: '月末盘点',
      registration_enabled: true, registration_status: 'expired', effective_start: null, effective_end: '2027-01-10T00:00:00Z' }
    vi.mocked(market.localEmployeeCronJobs).mockResolvedValueOnce({ jobs: [job, { ...job, employee_id: 'other', task: '隐藏作业' }] })
      .mockResolvedValueOnce({ jobs: [{ ...job, registration_status: 'upcoming' }] })
    vi.mocked(market.localSetEmployeeCronRegistration).mockResolvedValue({})
    const wrapper = mount(EmployeeScheduleRegistration, { props: { employeeId: 'mine' } })
    await flushPromises()
    expect(wrapper.text()).toContain('已到期')
    expect(wrapper.text()).not.toContain('隐藏作业')
    await wrapper.findAll('input')[0].setValue('2027-01-02T08:30')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(market.localSetEmployeeCronRegistration).toHaveBeenCalledWith('daily', true,
      { effective_start: '2027-01-02T08:30:00.000Z', effective_end: '2027-01-10T00:00:00Z' })
    expect(wrapper.text()).toContain('待生效')
  })
})

it('links only a settled task identity without treating admission observations as runs', async () => {
  const job = { employee_id: 'mine', task: '定时对账', schedule: 'monthly', weekdays: [], monthdays: [1, 15] }
  vi.mocked(market.localEmployeeCronJobs).mockResolvedValueOnce({ jobs: [
    { ...job, job_id: 'daily', result: { task_id: 'employee_cron_a' } },
    { ...job, job_id: 'waiting', admission_observation: { task_id: 'not-a-run' } },
    { ...job, job_id: 'invalid', result: { task_id: '   ' } },
  ] })
  const wrapper = mount(EmployeeScheduleRegistration, {
    props: { employeeId: 'mine' },
    global: { stubs: { RouterLink: { props: ['to'], template: '<a :data-task="to.query.task" :data-employee="to.query.employee" :data-route="to.name"><slot/></a>' } } },
  })
  await flushPromises()
  expect(wrapper.text()).toContain('每月 1、15 日')
  expect(wrapper.findAll('a')).toHaveLength(1)
  expect(wrapper.get('a').text()).toBe('历次运行')
  expect(wrapper.get('a').attributes()).toMatchObject({
    'data-task': 'employee_cron_a', 'data-employee': 'mine', 'data-route': 'employee-workbench',
  })
})
