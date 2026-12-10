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

  it('shows the local monthly plan and confirms its original rule without starting a run', async () => {
    const job = { job_id: 'twice', employee_id: 'mine', task: '月内复核',
      monthdays: [1, 15], monthly_rule: 'frozen', hour: 9, minute: 5, timezone: 'Asia/Shanghai',
      next_run_at: '2027-02-15T09:05:00+08:00', registration_enabled: false, effective_start: null, effective_end: null }
    vi.mocked(market.localEmployeeCronJobs).mockResolvedValue({ jobs: [job] })
    vi.mocked(market.localSetEmployeeCronRegistration).mockResolvedValue({})
    const wrapper = mount(EmployeeScheduleRegistration, { props: { employeeId: 'mine' } })
    await flushPromises()
    expect(wrapper.text()).toContain('每月 1、15 日 09:05（Asia/Shanghai）')
    expect(wrapper.text()).toContain(job.next_run_at)
    expect(wrapper.get('button').text()).toContain('确认月度计划')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(market.localSetEmployeeCronRegistration).toHaveBeenCalledWith('twice', true,
      { monthly_rule: 'frozen', effective_start: null, effective_end: null })
  })
})
