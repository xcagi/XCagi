import { flushPromises, shallowMount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick, ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useAgentTaskCenterStore } from '@/stores/agentTaskCenter'
import { setRuntimeTenantStorageScopeInput } from '@/utils/tenantStorageScopeRuntime'
import DutyRosterGraphPanel from '../../../admin-console/src/components/workflow/DutyRosterGraphPanel.vue'
import { ALL_PLANNED_IDS } from '../../../admin-console/src/components/workflow/dutyRoster/dutyRosterConstants'
import type { DutyRosterState } from '../../../admin-console/src/components/workflow/dutyRoster/useDutyRosterState'
import type { DutyData } from '../../../admin-console/src/components/workflow/dutyRoster/useDutyRosterData'

const api = vi.hoisted(() => ({
  llmStatus: vi.fn(), adminDutyGraphHealth: vi.fn(), getEmployeeStatus: vi.fn(),
  getEmployeeManifest: vi.fn(), adminEmployeeExecutionCapabilities: vi.fn(), adminYuangonOnboardRun: vi.fn(),
}))
vi.mock('../../../admin-console/src/api/xcmaxMarketProxy', async importOriginal => ({
  default: { ...(await importOriginal<typeof import('../../../admin-console/src/api/xcmaxMarketProxy')>()).default, ...api },
}))
vi.mock('@/api/xcmaxMarketProxy', async importOriginal => ({
  default: { ...(await importOriginal<typeof import('@/api/xcmaxMarketProxy')>()).default, ...api },
}))
vi.mock('@/composables/useLoopRuntimePanel', () => ({ useLoopRuntimePanel: () => ({ raw: ref({}), refresh: vi.fn() }) }))
vi.mock('@vue-flow/core', async importOriginal => ({
  ...await importOriginal<typeof import('@vue-flow/core')>(),
  useVueFlow: () => ({ fitView: vi.fn(async () => true) }),
}))

type ReadRecord = { kind: string; id: string; version: number; signal?: AbortSignal | null }
const samples: ReadRecord[] = []
let active = 0, peak = 0, version = 1, delay = 20_000
let rejectReads = false
let honorAbort = true
let wrapper: VueWrapper | undefined

function read(kind: string, id: string, options?: { signal?: AbortSignal | null }) {
  const captured = version
  samples.push({ kind, id, version: captured, signal: options?.signal })
  active++
  peak = Math.max(peak, active)
  return new Promise((resolve, reject) => {
    let settled = false
    const finish = (aborted = false) => {
      if (settled) return
      settled = true
      active--
      clearTimeout(timer)
      options?.signal?.removeEventListener('abort', onAbort)
      if (aborted) reject(new DOMException('Observation stopped', 'AbortError'))
      else if (rejectReads) reject(new Error('synthetic read failure'))
      else if (kind === 'status') resolve({
        execution_stats: { total_executions: captured, success_count: captured, success_rate: 100 },
        last_execution: `read-${captured}`,
      })
      else resolve({ manifest: {
        depends_on: captured === 1 ? ['prior-dependency'] : [],
        employee_config_v2: { cognition: { agent: { model: { provider: 'auto', model_name: `model-${captured}` } } }, actions: { handlers: ['echo'] } },
      } })
    }
    const onAbort = () => { if (honorAbort) finish(true) }
    const timer = setTimeout(finish, delay)
    options?.signal?.addEventListener('abort', onAbort, { once: true })
    if (options?.signal?.aborted) finish(true)
  })
}

function live() {
  return (wrapper!.vm as unknown as { $: { setupState: { state: DutyRosterState; data: DutyData; diag: { runLoopDutyRegistration: () => Promise<void> } } } }).$.setupState
}

async function openGraph() {
  const pinia = createPinia()
  setActivePinia(pinia)
  setRuntimeTenantStorageScopeInput({ tenantId: 7, localUserId: 1, accountKind: 'admin' })
  vi.spyOn(useAgentTaskCenterStore(), 'start').mockImplementation(() => {})
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div />' } }] })
  await router.push('/')
  await router.isReady()
  wrapper = shallowMount(DutyRosterGraphPanel, {
    props: { open: true },
    global: { plugins: [pinia, router], stubs: { teleport: true, transition: false, DutyRosterHeader: false } },
  })
  await flushPromises()
  await nextTick()
  return live()
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
  vi.clearAllMocks()
  localStorage.clear()
  samples.length = 0
  active = peak = 0
  version = 1
  delay = 20_000
  rejectReads = false
  honorAbort = true
  api.llmStatus.mockResolvedValue({ fernet_configured: true, providers: [] })
  api.adminDutyGraphHealth.mockResolvedValue({ ok: true, source: 'local', staffing: { planned_count: ALL_PLANNED_IDS.size, missing_employees: [], missing_local_employee_packs: [] } })
  api.adminEmployeeExecutionCapabilities.mockResolvedValue({ items: [] })
  api.getEmployeeStatus.mockImplementation((id, options) => read('status', id, options))
  api.getEmployeeManifest.mockImplementation((id, options) => read('manifest', id, options))
})

afterEach(async () => {
  wrapper?.unmount()
  wrapper = undefined
  await flushPromises()
  vi.clearAllTimers()
  vi.useRealTimers()
})

describe('original admin-console duty graph refresh ownership', () => {
  it.each([1_000, 8_000, 10_000, 20_000])('keeps the original six-read limit at %i ms and delivers all data', async latency => {
    delay = latency
    const { state } = await openGraph()
    expect(ALL_PLANNED_IDS.size).toBe(12)
    state.autoRefresh.value = true
    await nextTick()
    await vi.advanceTimersByTimeAsync(90_000)
    expect(peak).toBeLessThanOrEqual(6)
    // Stop only this sample's timer, allowing its accepted round to finish.
    state.autoRefresh.value = false
    await nextTick()
    await vi.advanceTimersByTimeAsync(100_000)
    expect(active).toBe(0)
    expect(state.loadingP2.value).toBe(false)
    for (const id of ALL_PLANNED_IDS) {
      expect(samples.some(row => row.id === id && row.kind === 'status')).toBe(true)
      expect(samples.some(row => row.id === id && row.kind === 'manifest')).toBe(true)
    }
  })

  it('coalesces manual refresh and publishes the latest complete round', async () => {
    const { state, data } = await openGraph()
    version = 2
    const currentRows = state.employees.value.filter(row => row.source === 'catalog')
    const first = data.loadPhase2(currentRows)
    const second = data.loadPhase2(currentRows)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(200_000)
    await Promise.all([first, second])
    expect(peak).toBeLessThanOrEqual(6)
    expect(state.loadingP2.value).toBe(false)
    for (const id of ALL_PLANNED_IDS) {
      expect(state.healthMap.value[id]?.total).toBe(2)
      expect(state.empLlmMap.value[id]?.model).toBe('model-2')
      expect(state.depsMap.value[id] ?? []).toEqual([])
    }
  })

  it('stops pending read batches on close and reopens with fresh data', async () => {
    const { state } = await openGraph()
    expect(active).toBe(6)
    const started = samples.length
    await wrapper!.setProps({ open: false })
    await flushPromises()
    await vi.advanceTimersByTimeAsync(200_000)
    expect(samples).toHaveLength(started)
    expect(active).toBe(0)
    expect(state.loadingP2.value).toBe(false)
    version = 2
    await wrapper!.setProps({ open: true })
    await flushPromises()
    await vi.advanceTimersByTimeAsync(80_000)
    expect(peak).toBeLessThanOrEqual(6)
    expect(state.healthMap.value[[...ALL_PLANNED_IDS][0]]?.total).toBe(2)
  })

  it('discards the old account round and reads under the replacement account', async () => {
    const { state } = await openGraph()
    version = 2
    setRuntimeTenantStorageScopeInput({ tenantId: 7, localUserId: 2, accountKind: 'admin' })
    await flushPromises()
    await vi.advanceTimersByTimeAsync(100_000)
    expect(peak).toBeLessThanOrEqual(6)
    for (const id of ALL_PLANNED_IDS) expect(state.healthMap.value[id]?.total).toBe(2)
  })

  it('releases failed reads and preserves the next manual observation', async () => {
    rejectReads = true
    const { state, data } = await openGraph()
    await vi.advanceTimersByTimeAsync(80_000)
    expect(state.loadingP2.value).toBe(false)
    expect(active).toBe(0)
    rejectReads = false
    version = 2
    const refreshed = data.loadPhase2(state.employees.value.filter(row => row.source === 'catalog'))
    await vi.advanceTimersByTimeAsync(80_000)
    await refreshed
    expect(peak).toBeLessThanOrEqual(6)
    expect(state.healthMap.value[[...ALL_PLANNED_IDS][0]]?.total).toBe(2)
  })

  it('holds the loading owner until late cancelled GETs settle, then serves the latest DOM refresh', async () => {
    honorAbort = false
    const { state } = await openGraph()
    state.showStatsDetail.value = true
    await nextTick()
    version = 2
    const button = wrapper!.findAll('button').find(node => node.text() === '↻')!
    await button.trigger('click')
    await flushPromises()
    expect(samples).toHaveLength(6)
    expect(samples.every(row => row.signal?.aborted)).toBe(true)
    expect(active).toBe(6)
    expect(state.loadingP2.value).toBe(true)
    await vi.advanceTimersByTimeAsync(20_000)
    expect(samples).toHaveLength(12)
    expect(active).toBe(6)
    expect(state.loadingP2.value).toBe(true)
    expect(wrapper!.text()).toContain('刷新中')
    expect(state.healthMap.value[[...ALL_PLANNED_IDS][0]]).toBeUndefined()
    await vi.advanceTimersByTimeAsync(80_000)
    expect(peak).toBe(6)
    expect(state.loadingP2.value).toBe(false)
    for (const id of ALL_PLANNED_IDS) expect(state.healthMap.value[id]?.total).toBe(2)
  })

  it('does not restart observation when initial health and LLM responses arrive after close', async () => {
    let finishHealth!: (value: unknown) => void
    let finishLlm!: (value: unknown) => void
    api.adminDutyGraphHealth.mockImplementationOnce(() => new Promise(resolve => { finishHealth = resolve }))
    api.llmStatus.mockImplementationOnce(() => new Promise(resolve => { finishLlm = resolve }))
    const { state } = await openGraph()
    expect(state.loading.value).toBe(true)
    await wrapper!.setProps({ open: false })
    finishHealth({ ok: true, staffing: { missing_employees: [] } })
    finishLlm({ providers: [], fernet_configured: true })
    await flushPromises()
    await vi.advanceTimersByTimeAsync(100_000)
    expect(samples).toHaveLength(0)
    expect(state.employees.value).toEqual([])
    expect(state.llmFernetConfigured.value).toBe(false)
    expect(state.loading.value).toBe(false)
  })

  it('stops the original timer and reads when the component unmounts', async () => {
    const { state } = await openGraph()
    state.autoRefresh.value = true
    await nextTick()
    const started = samples.length
    wrapper!.unmount()
    wrapper = undefined
    await flushPromises()
    expect(active).toBe(0)
    expect(samples.every(row => row.signal?.aborted)).toBe(true)
    await vi.advanceTimersByTimeAsync(120_000)
    expect(samples).toHaveLength(started)
    expect(state.loadingP2.value).toBe(false)
  })

  it('keeps an accepted read when auto refresh is switched off and removes stale dependencies on the next round', async () => {
    const { state, data } = await openGraph()
    state.autoRefresh.value = true
    await nextTick()
    state.autoRefresh.value = false
    await nextTick()
    expect(samples.every(row => !row.signal?.aborted)).toBe(true)
    await vi.advanceTimersByTimeAsync(80_000)
    for (const id of ALL_PLANNED_IDS) expect(state.depsMap.value[id]).toEqual(['prior-dependency'])
    version = 2
    const refreshed = data.loadPhase2(state.employees.value.filter(row => row.source === 'catalog'))
    await vi.advanceTimersByTimeAsync(80_000)
    await refreshed
    expect(samples).toHaveLength(48)
    for (const id of ALL_PLANNED_IDS) expect(state.depsMap.value[id]).toEqual([])
  })

  it('keeps a completed registration receipt without restarting reads after close', async () => {
    let finishRegistration!: (value: unknown) => void
    api.adminYuangonOnboardRun.mockImplementationOnce(() => new Promise(resolve => { finishRegistration = resolve }))
    const { state, diag } = await openGraph()
    state.loopRuntimeStatus.value = { roster_alignment: { remediation: {
      action: 'register_duty_employees', target_employee_ids: [[...ALL_PLANNED_IDS][0]],
    } } }
    const operation = diag.runLoopDutyRegistration()
    expect(api.adminYuangonOnboardRun).toHaveBeenCalledTimes(1)
    await wrapper!.setProps({ open: false })
    finishRegistration({ ok: true, onboarded: 1 })
    await operation
    await flushPromises()
    expect(api.adminDutyGraphHealth).toHaveBeenCalledTimes(1)
    expect(samples).toHaveLength(6)
    expect(active).toBe(0)
    version = 2
    await wrapper!.setProps({ open: true })
    await flushPromises()
    await vi.advanceTimersByTimeAsync(80_000)
    expect(state.healthMap.value[[...ALL_PLANNED_IDS][0]]?.total).toBe(2)
  })

  it('does not leave capability loading owned by a replaced empty selection', async () => {
    let finishCapabilities!: (value: unknown) => void
    api.adminEmployeeExecutionCapabilities.mockImplementationOnce(() => new Promise(resolve => { finishCapabilities = resolve }))
    const { state, data } = await openGraph()
    expect(state.capLoading.value).toBe(true)
    await data.loadCapabilities([])
    expect(state.capLoading.value).toBe(false)
    finishCapabilities({ items: [{ employee_id: [...ALL_PLANNED_IDS][0], executable: true }] })
    await flushPromises()
    expect(state.capabilityMap.value).toEqual({})
    expect(state.capLoading.value).toBe(false)
  })
})
