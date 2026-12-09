import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, KeepAlive, type VNode } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { setRuntimeTenantStorageScopeInput } from '../src/utils/tenantStorageScopeRuntime'
import MacControlPanel from '../../admin-console/src/components/admin/MacControlPanel.vue'

const api = vi.hoisted(() => ({ readFleet: vi.fn(), readTasks: vi.fn(), readTask: vi.fn(), submitControlTask: vi.fn(), lookupControlRequest: vi.fn(), cancelTask: vi.fn() }))
vi.mock('../src/api/macControl', () => api)

const task = (id = 'owned-task') => ({ id, state: 'running', request: { message: `目标 ${id}`, target: 'mac', mode: 'review' }, execution: {}, delivery: {} })
const fleet = (name = '当前账号设备') => ({ enabled: true, freshness: 'fresh', error: '', devices: [{ id: name, name, status: 'online', tools: [] }] })
const deferred = <T,>() => {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}
let wrapper: VueWrapper | undefined
async function openPanel() {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/devices', component: MacControlPanel },
    { path: '/other', component: { render: () => h('p', '其他交付标签') } },
  ] })
  await router.push('/devices')
  await router.isReady()
  const host = defineComponent({ setup: () => () => h(RouterView, {}, {
    default: ({ Component }: { Component: VNode }) => h(KeepAlive, {}, () => Component),
  }) })
  wrapper = mount(host, { global: { plugins: [router] } })
  await flushPromises()
  return { router, panel: wrapper.findComponent(MacControlPanel) }
}
async function tickMinute() {
  for (let tick = 0; tick < 4; tick++) { vi.advanceTimersByTime(15_000); await flushPromises() }
}
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  vi.resetAllMocks()
  sessionStorage.clear()
  setRuntimeTenantStorageScopeInput({ tenantId: 3, localUserId: 17, accountKind: 'admin' })
  api.readFleet.mockResolvedValue(fleet())
  api.readTasks.mockResolvedValue({ tasks: [task()] })
  api.readTask.mockImplementation(async (id: string) => ({ task: task(id), events: [] }))
})
afterEach(() => {
  wrapper?.unmount(); wrapper = undefined
  vi.useRealTimers()
  setRuntimeTenantStorageScopeInput(null)
})

describe('real Vue KeepAlive observation lifecycle', () => {
  it.each([false, true])('pauses hidden GETs and restores exactly one timer for 100 transitions (selected=%s)', async selected => {
    const { router, panel } = await openPanel()
    expect(api.readFleet).toHaveBeenCalledTimes(1)
    if (selected) { await panel.find('.tasks button').trigger('click'); await flushPromises() }
    for (let round = 0; round < 100; round++) {
      await router.push('/other'); await flushPromises()
      const calls = [api.readFleet, api.readTasks, api.readTask].map(fn => fn.mock.calls.length)
      expect(vi.getTimerCount()).toBe(0)
      await tickMinute()
      expect([api.readFleet, api.readTasks, api.readTask].map(fn => fn.mock.calls.length)).toEqual(calls)
      await router.push('/devices'); await flushPromises()
      expect(vi.getTimerCount()).toBe(1)
      expect(api.readFleet.mock.calls.length).toBe(calls[0] + 1)
      expect(api.readTasks.mock.calls.length).toBe(calls[1] + 1)
      expect(api.readTask.mock.calls.length).toBe(calls[2] + Number(selected))
    }
    wrapper!.unmount(); wrapper = undefined
    const count = api.readFleet.mock.calls.length
    await tickMinute()
    expect(api.readFleet.mock.calls.length).toBe(count)
    expect(vi.getTimerCount()).toBe(0)
    expect(api.cancelTask).not.toHaveBeenCalled()
  })

  it('clears the previous account while hidden without fetching, then resumes for the new owner', async () => {
    const { router, panel } = await openPanel()
    await panel.find('.tasks button').trigger('click'); await flushPromises()
    await panel.get('textarea').setValue('前账号未提交内容')
    await router.push('/other'); await flushPromises()
    const reads = api.readFleet.mock.calls.length
    setRuntimeTenantStorageScopeInput({ tenantId: 8, localUserId: 99, accountKind: 'admin' })
    await flushPromises()
    expect(api.readFleet.mock.calls.length).toBe(reads)
    expect(panel.text()).not.toContain('当前账号设备')
    expect(panel.find('.detail').exists()).toBe(false)
    expect(panel.get('textarea').element.value).toBe('')
    api.readFleet.mockResolvedValue(fleet('新账号设备'))
    api.readTasks.mockResolvedValue({ tasks: [] })
    await router.push('/devices'); await flushPromises()
    expect(api.readFleet.mock.calls.length).toBe(reads + 1)
    expect(wrapper!.text()).toContain('新账号设备')
    expect(wrapper!.text()).not.toContain('目标 owned-task')
  })

  it('aborts old fleet observation and rejects its late response after reactivation', async () => {
    const old = deferred<ReturnType<typeof fleet>>()
    api.readFleet.mockReturnValueOnce(old.promise)
    const { router } = await openPanel()
    const signal = api.readFleet.mock.calls[0][0] as AbortSignal
    await router.push('/other'); await flushPromises()
    const fresh = deferred<ReturnType<typeof fleet>>()
    api.readFleet.mockReturnValueOnce(fresh.promise)
    await router.push('/devices'); await flushPromises()
    expect(api.readFleet).toHaveBeenCalledTimes(2)
    old.resolve(fleet('已过期旧观测')); await flushPromises()
    expect((wrapper!.get('.mac-control > header > button').element as HTMLButtonElement).disabled).toBe(true)
    vi.advanceTimersByTime(15_000); await flushPromises()
    expect(api.readFleet).toHaveBeenCalledTimes(2)
    fresh.resolve(fleet('重新激活的新观测')); await flushPromises()
    expect(wrapper!.text()).toContain('重新激活的新观测')
    expect(wrapper!.text()).not.toContain('已过期旧观测')
    expect(signal?.aborted).toBe(true)
    expect(vi.getTimerCount()).toBe(1)
  })

  it('retires an old detail page without advancing its cursor or overwriting the new selection', async () => {
    const old = deferred<{ task: ReturnType<typeof task>; events: Array<{ id: number; state: string; created_at: number }> }>()
    api.readTasks.mockResolvedValue({ tasks: [task('old'), task('new')] })
    api.readTask.mockReturnValueOnce(old.promise)
    const { router, panel } = await openPanel()
    await panel.findAll('.tasks button')[0].trigger('click')
    const signal = api.readTask.mock.calls[0][2] as AbortSignal
    await router.push('/other'); await flushPromises()
    old.resolve({ task: task('old'), events: Array.from({ length: 200 }, (_, i) => ({ id: i + 1, state: 'running', created_at: 1 })) })
    await flushPromises()
    expect(panel.find('.detail').exists()).toBe(false)
    expect(api.readTask).toHaveBeenCalledTimes(1)
    expect(signal?.aborted).toBe(true)
    await router.push('/devices'); await flushPromises()
    await panel.findAll('.tasks button')[1].trigger('click'); await flushPromises()
    expect(panel.find('.detail').text()).toContain('任务 new')
    expect(panel.find('.detail').text()).not.toContain('任务 old')
    expect(api.readTask.mock.calls.map(args => args.slice(0, 2))).toEqual([['old', 0], ['new', 0]])
  })

  it('preserves the accepted background request and receipt across deactivation', async () => {
    const accepted = deferred<{ task: ReturnType<typeof task> }>()
    api.submitControlTask.mockReturnValueOnce(accepted.promise)
    const { router, panel } = await openPanel()
    await panel.get('textarea').setValue('原受理请求')
    await panel.get('form').trigger('submit')
    const key = api.submitControlTask.mock.calls[0][1]
    await router.push('/other'); await flushPromises()
    expect(Object.values(sessionStorage).some(value => value.includes(key))).toBe(true)
    const reads = api.readFleet.mock.calls.length
    accepted.resolve({ task: task('accepted-receipt') }); await flushPromises()
    expect(api.readFleet.mock.calls.length).toBe(reads)
    expect(api.cancelTask).not.toHaveBeenCalled()
    expect(api.submitControlTask).toHaveBeenCalledTimes(1)
    await router.push('/devices'); await flushPromises()
    expect(panel.find('.detail').text()).toContain('任务 accepted-receipt')
  })
})
