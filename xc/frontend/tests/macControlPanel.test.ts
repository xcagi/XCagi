import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { setRuntimeTenantStorageScopeInput } from '../src/utils/tenantStorageScopeRuntime'
import MacControlPanel from '../../admin-console/src/components/admin/MacControlPanel.vue'

const api = vi.hoisted(() => ({ readFleet: vi.fn(), readTasks: vi.fn(), readTask: vi.fn(), submitControlTask: vi.fn(), cancelTask: vi.fn() }))
vi.mock('../src/api/macControl', () => api)

beforeEach(() => setRuntimeTenantStorageScopeInput({ tenantId: 3, localUserId: 17, accountKind: 'admin' }))

describe('Mac control panel', () => {
  beforeEach(() => {
    vi.clearAllMocks(); sessionStorage.clear()
    api.readFleet.mockResolvedValue({ enabled: true, freshness: 'stale', observed_at: 1, error: 'offline', devices: [{ id: 'mac', name: 'Mac', status: 'online', tools: [] }] })
    api.readTasks.mockResolvedValue({ tasks: [] })
  })
  it('shows expired observations as unverified instead of online', async () => {
    const wrapper = mount(MacControlPanel)
    await flushPromises()
    expect(wrapper.text()).toContain('状态待核实')
    expect(wrapper.text()).toContain('数据缺失或过期')
    wrapper.unmount()
  })
  it('retires an in-flight submission on account change and recovers only for its original owner', async () => {
    let finish!: (result: unknown) => void
    api.submitControlTask.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const wrapper = mount(MacControlPanel)
    await flushPromises()
    await wrapper.get('textarea').setValue('原账号的任务')
    await wrapper.get('form').trigger('submit')
    const key = api.submitControlTask.mock.calls[0][1]

    setRuntimeTenantStorageScopeInput({ tenantId: 3, localUserId: 18, accountKind: 'admin' })
    await flushPromises()
    expect(wrapper.get('textarea').element.value).toBe('')
    finish({ task: { id: 'old-response', state: 'queued', request: { message: '原账号的任务' }, execution: {} } })
    await flushPromises()
    expect(wrapper.text()).not.toContain('原账号的任务')
    expect(wrapper.find('.detail').exists()).toBe(false)

    setRuntimeTenantStorageScopeInput({ tenantId: 3, localUserId: 17, accountKind: 'admin' })
    await flushPromises()
    expect(wrapper.get('textarea').element.value).toBe('原账号的任务')
    expect(api.submitControlTask).toHaveBeenCalledTimes(1)
    await wrapper.get('form').trigger('submit')
    expect(api.submitControlTask.mock.calls[1][1]).toBe(key)
    wrapper.unmount()
  })
  it('never restores an unowned draft or dispatches with an unresolved identity', async () => {
    sessionStorage.setItem('xcmax.mac-control.pending', JSON.stringify({ key: 'old-key', text: '旧账号内容' }))
    setRuntimeTenantStorageScopeInput({ tenantId: 3 })
    const wrapper = mount(MacControlPanel)
    await flushPromises()
    expect(wrapper.get('textarea').element.value).toBe('')
    await wrapper.get('textarea').setValue('新目标')
    await wrapper.get('form').trigger('submit')
    expect(api.submitControlTask).not.toHaveBeenCalled()
    setRuntimeTenantStorageScopeInput({ tenantId: 3, localUserId: 17 })
    await flushPromises()
    expect(wrapper.get('textarea').element.value).toBe('')
    wrapper.unmount()
  })
  it('keeps the original request when a successful HTTP response lacks the host task ID', async () => {
    api.submitControlTask.mockResolvedValue({ success: true, task: {} })
    const wrapper = mount(MacControlPanel)
    await flushPromises()
    await wrapper.get('textarea').setValue('核对宿主回执')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role=alert]').text()).toContain('宿主未返回任务编号')
    expect(wrapper.get('textarea').element.value).toBe('核对宿主回执')
    await wrapper.get('form').trigger('submit')
    expect(api.submitControlTask.mock.calls[1][1]).toBe(api.submitControlTask.mock.calls[0][1])
    wrapper.unmount()
  })
  it('retains the idempotency key after response loss and remount', async () => {
    api.submitControlTask.mockRejectedValue(new Error('lost response'))
    let wrapper = mount(MacControlPanel)
    await flushPromises()
    await wrapper.get('textarea').setValue('检查设备')
    await wrapper.get('form').trigger('submit'); await flushPromises()
    const key = api.submitControlTask.mock.calls[0][1]
    wrapper.unmount()
    wrapper = mount(MacControlPanel)
    await flushPromises()
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('检查设备')
    await wrapper.get('form').trigger('submit'); await flushPromises()
    expect(api.submitControlTask.mock.calls[1][1]).toBe(key)
    wrapper.unmount()
  })
})

it('keeps malformed customer evidence visible without claiming completion', async () => {
  sessionStorage.clear()
  api.readFleet.mockResolvedValue({ enabled: true, freshness: 'fresh', devices: [] })
  const task = { id: 'fixture', state: 'execution_completed', request: { message: 'fixture' }, execution: {}, delivery: { status: 'not_verified' } }
  api.readTasks.mockResolvedValue({ tasks: [task] })
  api.readTask.mockResolvedValue({ task: { ...task, facts: { observed_at: 1, tickets: [{ id: 1, error: 'invalid_delivery_evidence' }] } }, events: [] })
  const wrapper = mount(MacControlPanel)
  await flushPromises()
  const button = wrapper.findAll('button').find(button => button.text().includes('fixture'))
  expect(button).toBeTruthy()
  await button!.trigger('click'); await flushPromises()
  expect(wrapper.text()).toContain('证据读取失败，状态待核实')
  expect(wrapper.text()).not.toContain('业务系统已完成交付')
  wrapper.unmount()
})

it('separates release phases and distrusts a fresh cached fleet after a read error', async () => {
  sessionStorage.clear()
  api.readFleet.mockResolvedValue({ enabled: true, freshness: 'fresh', error: 'offline', devices: [{ id: 'mac', name: 'Mac', status: 'online', tools: [] }] })
  const task = { id: 'stages', state: 'execution_completed', request: { message: '阶段核验' }, execution: {}, delivery: { status: 'not_verified' }, delivery_trace: { freshness: 'fresh', observed_at: 1, stages: [{ name: 'tests', state: 'passed', source: 'github_check_runs' }, { name: 'merged', state: 'pending', source: 'github_pull_request' }, { name: 'business', state: 'unknown', source: 'customer_delivery_receipts' }] } }
  api.readTasks.mockResolvedValue({ tasks: [task] })
  api.readTask.mockResolvedValue({ task, events: [] })
  const wrapper = mount(MacControlPanel)
  await flushPromises()
  expect(wrapper.text()).toContain('状态待核实')
  await wrapper.findAll('button').find(button => button.text() === '阶段核验')!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('CI 测试：检查通过')
  expect(wrapper.text()).toContain('主线合并：等待中')
  expect(wrapper.text()).toContain('客户业务验收：待核实')
  wrapper.unmount()
})
