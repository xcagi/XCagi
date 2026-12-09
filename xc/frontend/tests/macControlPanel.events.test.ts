import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { h, KeepAlive, ref } from 'vue'
import MacControlPanel from '../../admin-console/src/components/admin/MacControlPanel.vue'
import { setRuntimeTenantStorageScopeInput } from '../src/utils/tenantStorageScopeRuntime'

const api = vi.hoisted(() => ({ readFleet: vi.fn(), readTasks: vi.fn(), readTask: vi.fn(), submitControlTask: vi.fn(), lookupControlRequest: vi.fn(), cancelTask: vi.fn() }))
vi.mock('../src/api/macControl', () => api)
const task = (id = 'history') => ({ id, state: 'running', request: { message: `目标 ${id}` }, execution: {}, delivery: {} })
const rows = (count: number, start = 1) => Array.from({ length: count }, (_, i) => ({ id: start + i, state: 'running', created_at: start + i, detail: { receipt: `original-${start + i}` } }))
let history = rows(0)
let wrapper: VueWrapper | undefined
function page(id: string, after = 0, _signal?: AbortSignal, before?: number, eventLimit = 200) {
  const events = before === undefined ? history.filter(e => e.id > after).slice(0, eventLimit) : history.filter(e => e.id < before).slice(-eventLimit)
  return { task: task(id), events, cursor: events.at(-1)?.id ?? after,
    has_previous: !!events.length && history.some(e => e.id < events[0].id),
    has_more: !!events.length && history.some(e => e.id > events.at(-1)!.id) }
}
async function open(count: number) {
  history = rows(count)
  wrapper = mount(MacControlPanel)
  await flushPromises()
  await wrapper.get('.tasks button').trigger('click'); await flushPromises()
  return wrapper
}
function state(panel: VueWrapper) { return (panel.vm.$ as any).setupState }
function button(panel: VueWrapper, text: string) { return panel.findAll('button').find(b => b.text() === text)! }
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  vi.resetAllMocks(); sessionStorage.clear()
  setRuntimeTenantStorageScopeInput({ tenantId: 3, localUserId: 17, accountKind: 'admin' })
  api.readFleet.mockResolvedValue({ enabled: true, freshness: 'fresh', devices: [] })
  api.readTasks.mockResolvedValue({ tasks: [task()] })
  api.readTask.mockImplementation(async (...args: Parameters<typeof page>) => page(...args))
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined; vi.useRealTimers(); setRuntimeTenantStorageScopeInput(null) })

it.each([1000, 10000])('keeps bounded objects/DOM while every one of %i original events remains queryable both ways', async count => {
  const panel = await open(count)
  const seen: number[] = []
  do {
    expect(state(panel).events.length).toBeLessThanOrEqual(200)
    expect(panel.findAll('.task-events [data-row-id]').length).toBeLessThanOrEqual(100)
    seen.push(...state(panel).events.map((e: { id: number }) => e.id))
    if (!state(panel).eventHasMore) break
    await button(panel, '后续事件').trigger('click'); await flushPromises()
  } while (seen.length <= count)
  expect(seen).toEqual(history.map(e => e.id))
  const backwards: number[] = []
  while (state(panel).eventHasPrevious) {
    await button(panel, '较早事件').trigger('click'); await flushPromises()
    backwards.unshift(...state(panel).events.map((e: { id: number }) => e.id))
  }
  expect(backwards).toEqual(history.slice(0, -200).map(e => e.id))
  expect(state(panel).events[0].detail).toEqual({ receipt: 'original-1' })
  expect(api.submitControlTask).not.toHaveBeenCalled(); expect(api.cancelTask).not.toHaveBeenCalled()
})

it('keeps the same array for empty refreshes and does not index/rebuild historical events', async () => {
  const panel = await open(200)
  const original = state(panel).events
  for (let tick = 0; tick < 5; tick++) { vi.advanceTimersByTime(15000); await flushPromises() }
  expect(state(panel).events).toBe(original)
  expect(api.readTask.mock.calls.map(call => call[1])).toEqual([0, 200, 200, 200, 200, 200])
})

it('deduplicates a repeated receipt, fills only the current window and never skips the overflow cursor', async () => {
  const panel = await open(195)
  history = rows(205)
  api.readTask.mockResolvedValueOnce({ ...page('history', 195), events: [...rows(2, 194), ...rows(10, 196)] })
  await panel.get('header button').trigger('click'); await flushPromises()
  expect(state(panel).events.map((e: { id: number }) => e.id)).toEqual(rows(200).map(e => e.id))
  const original = state(panel).events
  await panel.get('header button').trigger('click'); await flushPromises()
  expect(state(panel).events).toBe(original)
  expect(state(panel).eventHasMore).toBe(true)
  await button(panel, '后续事件').trigger('click'); await flushPromises()
  expect(api.readTask.mock.lastCall?.[1]).toBe(200)
  expect(state(panel).events.map((e: { id: number }) => e.id)).toEqual([201, 202, 203, 204, 205])
  await button(panel, '较早事件').trigger('click'); await flushPromises()
  expect(api.readTask.mock.lastCall?.[3]).toBe(201)
  expect(state(panel).events.map((e: { id: number }) => e.id)).toEqual(rows(200).map(e => e.id))
})

it('preserves the original page on failed reads and retries its original cursor', async () => {
  const panel = await open(401)
  const original = state(panel).events
  api.readTask.mockRejectedValueOnce(new Error('synthetic observation unavailable'))
  await button(panel, '后续事件').trigger('click'); await flushPromises()
  expect(state(panel).events).toBe(original)
  expect(panel.get('[role=alert]').text()).toContain('synthetic observation unavailable')
  await button(panel, '后续事件').trigger('click'); await flushPromises()
  expect(api.readTask.mock.calls.slice(-2).map(call => call[1])).toEqual([200, 200])
  expect(state(panel).events[0].id).toBe(201)
})

it('does not let an automatic refresh cancel the user\'s pending history page', async () => {
  const panel = await open(401)
  let release!: (value: ReturnType<typeof page>) => void
  api.readTask.mockReturnValueOnce(new Promise(resolve => { release = resolve }))
  await button(panel, '后续事件').trigger('click')
  const signal = api.readTask.mock.lastCall?.[2] as AbortSignal
  vi.advanceTimersByTime(15000); await flushPromises()
  expect(api.readFleet).toHaveBeenCalledTimes(2)
  expect(api.readTask).toHaveBeenCalledTimes(2)
  expect(signal.aborted).toBe(false)
  release(page('history', 200)); await flushPromises()
  expect(state(panel).events[0].id).toBe(201)
  expect(state(panel).events.at(-1).id).toBe(400)
  expect(state(panel).eventLoading).toBe(false)
})

it('retires a held history page on KeepAlive deactivation, then isolates the next account', async () => {
  history = rows(401)
  const shown = ref(true)
  wrapper = mount({ setup: () => () => h(KeepAlive, {}, () => shown.value ? h(MacControlPanel) : null) })
  await flushPromises()
  const panel = wrapper.findComponent(MacControlPanel)
  await panel.get('.tasks button').trigger('click'); await flushPromises()
  const original = state(panel).events
  let release!: (value: ReturnType<typeof page>) => void
  api.readTask.mockReturnValueOnce(new Promise(resolve => { release = resolve }))
  await button(panel, '后续事件').trigger('click')
  const signal = api.readTask.mock.lastCall?.[2] as AbortSignal
  shown.value = false; await flushPromises()
  expect(signal.aborted).toBe(true)
  release(page('history', 200)); await flushPromises()
  expect(state(panel).events).toBe(original)
  const reads = api.readTask.mock.calls.length
  vi.advanceTimersByTime(60000); await flushPromises()
  expect(api.readTask).toHaveBeenCalledTimes(reads)
  shown.value = true; await flushPromises()
  expect(state(panel).events).toBe(original)
  expect(state(panel).eventHasMore).toBe(true)
  setRuntimeTenantStorageScopeInput({ tenantId: 8, localUserId: 99, accountKind: 'admin' })
  await flushPromises()
  expect(state(panel).events).toEqual([])
  expect(state(panel).eventHasPrevious).toBe(false); expect(state(panel).eventHasMore).toBe(false)
  expect(panel.find('.detail').exists()).toBe(false)
})

it.each([1000, 10000])('probes at most one event per full-page refresh for %i records without skipping the next page', async count => {
  const panel = await open(count)
  const original = state(panel).events
  for (let tick = 0; tick < 30; tick++) { vi.advanceTimersByTime(15000); await flushPromises() }
  expect(api.readTask.mock.calls.slice(1).map(call => [call[1], call[4]])).toEqual(Array.from({ length: 30 }, () => [200, 1]))
  expect(state(panel).events).toBe(original)
  expect(state(panel).eventHasMore).toBe(true)
  await button(panel, '后续事件').trigger('click'); await flushPromises()
  expect(api.readTask.mock.lastCall?.[4]).toBeUndefined()
  expect(state(panel).events.map((e: { id: number }) => e.id)).toEqual(rows(200, 201).map(e => e.id))
})

it('detects later events on a full last page and tolerates an older server ignoring the probe limit', async () => {
  const panel = await open(200)
  const original = state(panel).events
  await panel.get('header button').trigger('click'); await flushPromises()
  expect(state(panel).eventHasMore).toBe(false)
  history = rows(401)
  api.readTask.mockResolvedValueOnce(page('history', 200))
  await panel.get('header button').trigger('click'); await flushPromises()
  expect(state(panel).eventHasMore).toBe(true)
  expect(state(panel).events).toBe(original)
  await button(panel, '后续事件').trigger('click'); await flushPromises()
  expect(state(panel).events[0].id).toBe(201)
})
