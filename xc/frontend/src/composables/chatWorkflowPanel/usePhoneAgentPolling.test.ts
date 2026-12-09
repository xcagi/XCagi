import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref } from 'vue'
import { mount } from '@vue/test-utils'
import { invalidateEnterpriseSessionCache, markEnterpriseSessionValid } from '@/utils/authSessionCache'
import { updateProductReadAccountScope } from '@/utils/productReadAccountScope'
import { usePhoneAgentPolling, type PhoneAgentPollingDeps } from './usePhoneAgentPolling'

const fetchMock = vi.fn()
beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(1000); vi.stubGlobal('fetch', fetchMock); fetchMock.mockReset() })
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks() })
function setup() {
  const deps = {
    getModsForUi: () => [{ id: 'phone-mod', workflow_employees: ['enabled', 'disabled', 'missing'].map((id) => ({ id, label: id, phone_agent_base_path: id })) }] as ReturnType<PhoneAgentPollingDeps['getModsForUi']>,
    readWorkflowEmployeeEnabledMap: vi.fn(() => ({ enabled: true, disabled: false, missing: true })),
    resolveWorkflowEmployeePanelMeta: (id: string) => id === 'missing' ? null : { title: id, summary: id },
    onStatusUpdate: vi.fn(), resolvePhoneChannelByEmployee: vi.fn((): 'adb' | 'wechat' => 'adb'),
    getPhoneAgentApiBase: vi.fn(() => '/api/mod/phone/'),
  }
  return { deps, poll: usePhoneAgentPolling(deps) }
}
function reply(body: unknown, status = 200) {
  fetchMock.mockResolvedValueOnce(new Response(typeof body === 'string' ? body : JSON.stringify(body), { status }))
}

describe('phone agent polling and recovery', () => {
  it('filters disabled employees and missing metadata, and avoids undeclared endpoints', async () => {
    const { deps, poll } = setup()
    expect(poll.getEnabledPhoneEmployeeIds()).toEqual(['enabled'])
    deps.getPhoneAgentApiBase.mockReturnValue('')
    await poll.requestPhoneAgentStart('enabled')
    expect(await poll.fetchPhoneAgentStatusPayload('enabled')).toEqual({ lastPolledAt: 1000, running: false, fetchError: '当前为原版模式或未加载 Mod，无电话扩展接口' })
    expect(fetchMock).not.toHaveBeenCalled()
  })
  it('routes host Mod requests through the configured prefix and does not forward host headers to external services', async () => {
    vi.stubGlobal('__XCMAX_API_BASE__', '/fhd-api')
    document.cookie = 'csrf_token=phone-test; path=/'
    try {
      const { deps, poll } = setup()
      reply({ success: true })
      await poll.requestPhoneAgentStart('enabled')
      expect(fetchMock).toHaveBeenLastCalledWith('/fhd-api/api/mod/phone/start?channel=adb', expect.objectContaining({
        headers: expect.objectContaining({ 'X-CSRF-Token': 'phone-test' }),
      }))
      deps.getPhoneAgentApiBase.mockReturnValue('https://phone.example.test')
      reply({ success: true })
      await poll.requestPhoneAgentStart('enabled')
      expect(fetchMock).toHaveBeenLastCalledWith('https://phone.example.test/start?channel=adb', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"channel":"adb"}',
      })
    } finally {
      document.cookie = 'csrf_token=; Max-Age=0; path=/'
    }
  })
  it.each([
    [{ success: true }, 200, null], [{ message: ' denied ' }, 400, 'denied'], [{ error: ' blocked ' }, 400, 'blocked'],
    [{}, 200, '未知错误'], [{}, 503, 'HTTP 503'], ['bad gateway', 502, 'HTTP 502 | body: bad gateway'], ['', 500, 'HTTP 500'],
  ])('reports start response %j without aborting polling', async (body, status, warning) => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    reply(body, status)
    await setup().poll.requestPhoneAgentStart('enabled')
    expect(fetchMock).toHaveBeenCalledWith('/api/mod/phone/start?channel=adb', expect.objectContaining({
      method: 'POST', credentials: 'include', headers: expect.objectContaining({ 'Content-Type': 'application/json' }), body: '{"channel":"adb"}',
    }))
    if (warning) expect(warn).toHaveBeenCalledWith('[奇士美 PRO] phone-agent/start:', warning)
    else expect(warn).not.toHaveBeenCalled()
  })
  it.each([
    [{ success: true, data: { running: true } }, 200, { running: true }],
    [{ message: ' failure ' }, 500, { running: false, fetchError: 'failure' }],
    [{}, 404, { running: false, fetchError: 'HTTP 404（请确认路径为 /api/mod/phone/status，勿使用 /statu 等拼写错误）' }],
    [{}, 503, { running: false, fetchError: 'HTTP 503' }], ['invalid json', 200, { running: false, fetchError: '响应缺少 data' }],
  ])('normalizes status response %j', async (body, status, expected) => {
    reply(body, status)
    expect(await setup().poll.fetchPhoneAgentStatusPayload('enabled')).toEqual({ ...expected, lastPolledAt: 1000 })
    expect(fetchMock).toHaveBeenCalledWith('/api/mod/phone/status?channel=adb', expect.objectContaining({ credentials: 'include' }))
  })
  it.each([new Error('network'), 'network'])('contains network failures %s', async (error) => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    fetchMock.mockRejectedValue(error)
    const { poll } = setup()
    await poll.requestPhoneAgentStart('enabled')
    expect(warn).toHaveBeenCalledWith('[奇士美 PRO] phone-agent/start 请求失败:', error)
    expect(await poll.fetchPhoneAgentStatusPayload('enabled')).toMatchObject({ running: false, fetchError: 'network' })
  })
  it.each([false, true])('restarts a stopped backend and stops after all employees are disabled, first running=%s', async (running) => {
    const { deps, poll } = setup()
    reply({ success: true, data: { running } })
    if (!running) { reply({ success: true }); reply({ success: true, data: { running: true } }) }
    poll.startPhoneAgentStatusPoll()
    expect(poll.isPollActive()).toBe(true)
    await vi.advanceTimersByTimeAsync(0)
    expect(deps.onStatusUpdate).toHaveBeenCalledWith('enabled', { running: true, lastPolledAt: 1000 })
    expect(fetchMock).toHaveBeenCalledTimes(running ? 1 : 3)
    deps.readWorkflowEmployeeEnabledMap.mockReturnValue({ enabled: false, disabled: false, missing: false })
    await vi.advanceTimersByTimeAsync(2000)
    expect(poll.isPollActive()).toBe(false)
    poll.stopPhoneAgentStatusPoll()
    expect(vi.getTimerCount()).toBe(0)
  })

  it.each([
    ['/api/mod/phone/', 'headers'], ['https://phone.example.test', 'headers'],
    ['/api/mod/phone/', 'body'], ['https://phone.example.test', 'body'],
  ])('bounds %s status %s and keeps the next tick read-only', async (base, phase) => {
    vi.stubGlobal('__XCMAX_API_BASE__', '/fhd-api')
    const { deps, poll } = setup()
    deps.getPhoneAgentApiBase.mockReturnValue(base)
    const pending = (signal: AbortSignal) => new Promise<never>((_, reject) => {
      signal?.addEventListener('abort', () => reject(signal.reason), { once: true })
    })
    fetchMock.mockImplementationOnce((_url, init) => phase === 'headers'
      ? pending(init?.signal)
      : Promise.resolve({ ok: true, json: () => pending(init?.signal) }))
    fetchMock.mockImplementation(() => Promise.resolve(new Response(JSON.stringify({ success: true, data: { running: true } }))))
    try {
      poll.startPhoneAgentStatusPoll()
      await vi.advanceTimersByTimeAsync(0)
      expect(fetchMock).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(10000)
      expect(deps.onStatusUpdate).toHaveBeenCalledWith('enabled', {
        running: false, lastPolledAt: 1000, fetchError: '电话员工状态读取超时',
      })
      expect(deps.onStatusUpdate).toHaveBeenLastCalledWith('enabled', expect.objectContaining({ running: true }))
      expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(2)
      expect(fetchMock.mock.calls.every(([url]) => String(url).includes('/status?'))).toBe(true)
    } finally { poll.stopPhoneAgentStatusPoll() }
    expect(vi.getTimerCount()).toBe(0)
  })

  it('aborts only the active status read when polling restarts', async () => {
    vi.stubGlobal('__XCMAX_API_BASE__', '/fhd-api')
    const { deps, poll } = setup()
    let signal: AbortSignal | undefined
    fetchMock.mockImplementationOnce((_url, init) => new Promise<never>((_, reject) => {
      signal = init?.signal
      signal?.addEventListener('abort', () => reject(signal?.reason), { once: true })
    }))
    try {
      poll.startPhoneAgentStatusPoll()
      await vi.advanceTimersByTimeAsync(0)
      reply({ success: true, data: { running: true } })
      poll.startPhoneAgentStatusPoll()
      await vi.advanceTimersByTimeAsync(2000)
      expect(signal?.aborted).toBe(true)
      expect(fetchMock).toHaveBeenCalledTimes(2)
      expect(deps.onStatusUpdate).toHaveBeenCalledTimes(1)
      expect(deps.onStatusUpdate).toHaveBeenCalledWith('enabled', { running: true, lastPolledAt: 3000 })
    } finally { poll.stopPhoneAgentStatusPoll() }
  })

  it('keeps 100 healthy ticks read-only', async () => {
    const { deps, poll } = setup()
    fetchMock.mockImplementation(() => Promise.resolve(new Response(JSON.stringify({ success: true, data: { running: true } }))))
    poll.startPhoneAgentStatusPoll()
    await vi.advanceTimersByTimeAsync(198000)
    expect(fetchMock).toHaveBeenCalledTimes(100)
    expect(fetchMock.mock.calls.every(([url]) => String(url).includes('/status?'))).toBe(true)
    expect(deps.onStatusUpdate).toHaveBeenCalledTimes(100)
    poll.stopPhoneAgentStatusPoll()
  })
  it.each([
    {}, { running: false, phone_agent_manager_load_failed: true },
    { running: false, phone_agent_get_status_failed: true },
    { running: false, phone_agent_status_route_failed: true },
  ])('does not start on unknown or degraded status %j', async (data) => {
    const { poll } = setup()
    reply({ success: true, data })
    poll.startPhoneAgentStatusPoll()
    await vi.advanceTimersByTimeAsync(0)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    poll.stopPhoneAgentStatusPoll()
  })
  it('does not start from an unsuccessful HTTP response', async () => {
    const { poll } = setup()
    reply({ success: true, data: { running: false } }, 503)
    poll.startPhoneAgentStatusPoll()
    await vi.advanceTimersByTimeAsync(0)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    poll.stopPhoneAgentStatusPoll()
  })
  it.each(['stop', 'disable', 'endpoint', 'channel', 'restart'])('ignores stale slow status after %s', async (change) => {
    const { deps, poll } = setup()
    let release!: (response: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { release = resolve }))
    poll.startPhoneAgentStatusPoll()
    await vi.advanceTimersByTimeAsync(200000)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    if (change === 'stop') poll.stopPhoneAgentStatusPoll()
    if (change === 'disable') deps.readWorkflowEmployeeEnabledMap.mockReturnValue({ enabled: false, disabled: false, missing: false })
    if (change === 'endpoint') deps.getPhoneAgentApiBase.mockReturnValue('/api/mod/other/')
    if (change === 'channel') deps.resolvePhoneChannelByEmployee.mockReturnValue('wechat')
    if (change === 'restart') poll.startPhoneAgentStatusPoll()
    release(new Response(JSON.stringify({ success: true, data: { running: false } })))
    await vi.advanceTimersByTimeAsync(0)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(deps.onStatusUpdate).not.toHaveBeenCalled()
    if (change === 'restart') {
      reply({ success: true, data: { running: true } })
      await vi.advanceTimersByTimeAsync(2000)
      expect(deps.onStatusUpdate).toHaveBeenCalledTimes(1)
    }
    poll.stopPhoneAgentStatusPoll()
  })


  it.each([
    ['account', 'status'], ['round-trip', 'status'], ['relogin', 'status'],
    ['account', 'start'], ['round-trip', 'start'], ['relogin', 'start'],
  ])('retires %s identity while %s is in flight at the same endpoint', async (change, phase) => {
    updateProductReadAccountScope({ tenantId: 1, localUserId: 11 })
    const { deps, poll } = setup()
    let release!: (response: Response) => void
    if (phase === 'start') reply({ success: true, data: { running: false } })
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { release = resolve }))
    try {
      poll.startPhoneAgentStatusPoll()
      await vi.advanceTimersByTimeAsync(0)
      const sent = phase === 'status' ? 1 : 2
      expect(fetchMock).toHaveBeenCalledTimes(sent)
      expect(String(fetchMock.mock.calls.at(-1)?.[0])).toContain(
        phase === 'status' ? '/status?channel=adb' : '/start?channel=adb',
      )
      if (change === 'relogin') {
        invalidateEnterpriseSessionCache()
        markEnterpriseSessionValid()
      } else {
        updateProductReadAccountScope({ tenantId: 1, localUserId: 22 })
        if (change === 'round-trip') {
          updateProductReadAccountScope({ tenantId: 1, localUserId: 11 })
        }
      }
      release(new Response(JSON.stringify(
        phase === 'status' ? { success: true, data: { running: false } } : { success: true },
      )))
      await vi.advanceTimersByTimeAsync(0)
      expect(fetchMock).toHaveBeenCalledTimes(sent)
      expect(deps.onStatusUpdate).not.toHaveBeenCalled()

      reply({ success: true, data: { running: true } })
      await vi.advanceTimersByTimeAsync(2000)
      expect(fetchMock).toHaveBeenCalledTimes(sent + 1)
      expect(String(fetchMock.mock.calls.at(-1)?.[0])).toContain('/status?channel=adb')
      expect(deps.onStatusUpdate).toHaveBeenCalledTimes(1)
      expect(deps.onStatusUpdate).toHaveBeenCalledWith(
        'enabled', { running: true, lastPolledAt: 3000 },
      )
    } finally {
      poll.stopPhoneAgentStatusPoll()
      updateProductReadAccountScope()
      invalidateEnterpriseSessionCache()
    }
  })

  it('stops the two-second phone poll when the cached chat page is left', async () => {
    const visible = ref(true)
    let poll!: ReturnType<typeof usePhoneAgentPolling>
    const Child = defineComponent({
      setup() {
        const deps = {
          getModsForUi: () => [{ id: 'phone-mod', workflow_employees: [{ id: 'enabled', label: 'enabled', phone_agent_base_path: 'enabled' }] }] as ReturnType<PhoneAgentPollingDeps['getModsForUi']>,
          readWorkflowEmployeeEnabledMap: () => ({ enabled: true }),
          resolveWorkflowEmployeePanelMeta: () => ({ title: 'enabled', summary: 'enabled' }),
          onStatusUpdate: vi.fn(),
          resolvePhoneChannelByEmployee: () => 'adb' as const,
          getPhoneAgentApiBase: () => '/api/mod/phone/',
        }
        poll = usePhoneAgentPolling(deps)
        poll.startPhoneAgentStatusPoll()
        return () => h('div')
      },
    })
    const Root = defineComponent({
      components: { Child },
      setup() { return { visible } },
      template: '<keep-alive><Child v-if="visible" /></keep-alive>',
    })
    fetchMock.mockImplementation(() => Promise.resolve(new Response(JSON.stringify({ success: true, data: { running: true } }), { status: 200 })))
    const wrapper = mount(Root)
    await vi.advanceTimersByTimeAsync(0)
    expect(poll.isPollActive()).toBe(true)
    const calls = fetchMock.mock.calls.length
    visible.value = false
    await wrapper.vm.$nextTick()
    expect(poll.isPollActive()).toBe(false)
    await vi.advanceTimersByTimeAsync(8000)
    expect(fetchMock.mock.calls.length).toBe(calls)
    visible.value = true
    await wrapper.vm.$nextTick()
    expect(poll.isPollActive()).toBe(true)
    wrapper.unmount()
  })

  it('stops an orphaned phone poll when the visible chat page leaves', async () => {
    const visible = ref(true)
    const polls: Array<ReturnType<typeof usePhoneAgentPolling>> = []
    const Child = defineComponent({
      setup() {
        const deps = {
          getModsForUi: () => [{ id: 'phone-mod', workflow_employees: [{ id: 'enabled', label: 'enabled', phone_agent_base_path: 'enabled' }] }] as ReturnType<PhoneAgentPollingDeps['getModsForUi']>,
          readWorkflowEmployeeEnabledMap: () => ({ enabled: true }),
          resolveWorkflowEmployeePanelMeta: () => ({ title: 'enabled', summary: 'enabled' }),
          onStatusUpdate: vi.fn(),
          resolvePhoneChannelByEmployee: () => 'adb' as const,
          getPhoneAgentApiBase: () => '/api/mod/phone/',
        }
        const poll = usePhoneAgentPolling(deps)
        poll.startPhoneAgentStatusPoll()
        polls.push(poll)
        return () => h('div')
      },
    })
    const Root = defineComponent({
      components: { Child },
      setup() { return { visible } },
      template: '<div><keep-alive><Child v-if="visible" /></keep-alive><Child /></div>',
    })
    fetchMock.mockImplementation(() => Promise.resolve(new Response(JSON.stringify({ success: true, data: { running: true } }), { status: 200 })))
    const wrapper = mount(Root)
    await vi.advanceTimersByTimeAsync(0)
    expect(polls).toHaveLength(2)
    expect(polls.every((poll) => poll.isPollActive())).toBe(true)
    const calls = fetchMock.mock.calls.length
    visible.value = false
    await wrapper.vm.$nextTick()
    expect(polls.every((poll) => poll.isPollActive())).toBe(false)
    polls.forEach((poll) => poll.startPhoneAgentStatusPoll())
    expect(polls.every((poll) => poll.isPollActive())).toBe(false)
    await vi.advanceTimersByTimeAsync(8000)
    expect(fetchMock.mock.calls.length).toBe(calls)
    wrapper.unmount()
  })
})
