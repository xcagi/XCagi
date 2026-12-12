import { mount } from '@vue/test-utils'
import ButlerProgressOverlay from '../../components/floating-agent/ButlerProgressOverlay.vue'
import { ApiError } from '../../infrastructure/http/client'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useAgentStore } from '../../stores/agent'
import { useAuthStore } from '../../stores/auth'
import { useButlerOrchestrator } from './useButlerOrchestrator'

const mocks = vi.hoisted(() => ({ restore: vi.fn(), start: vi.fn(), read: vi.fn(), go: vi.fn() }))

vi.mock('vue-router', () => ({
  useRoute: () => ({ name: 'mod-authoring', params: { modId: 'original-mod' } }),
  useRouter: () => ({ go: mocks.go }),
}))
vi.mock('../../api', () => ({
  api: { restoreModSnapshot: mocks.restore, butlerOrchestrateStart: mocks.start, workbenchGetSession: mocks.read },
}))

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => { resolve = done })
  return { promise, resolve }
}

function invalidate(kind: 'account' | 'clear' | 'stop') {
  if (kind === 'account') useAuthStore().user = { id: 22, username: 'B', is_admin: false }
  else if (kind === 'clear') useAgentStore().clearMessages()
  else useAgentStore().stopRequest()
}

describe('orchestration account and conversation ownership', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.useFakeTimers()
    vi.clearAllMocks()
    useAuthStore().user = { id: 11, username: 'A', is_admin: false }
    mocks.start.mockResolvedValue({ session_id: 'A-session', status: 'running' })
    mocks.read.mockResolvedValue({ id: 'A-session', user_id: 11, status: 'done', steps: [] })
  })
  afterEach(() => {
    vi.clearAllTimers()
    vi.useRealTimers()
  })

  function failedOverlay() {
    useAgentStore().orchestrationSession = {
      sessionId: 'A-session', steps: [], status: 'error',
      artifact: { target_type: 'mod', target_id: 'original-mod', snapshot: { snap_id: 'abc123456789' } },
    }
    return mount(ButlerProgressOverlay)
  }

  it.each([{}, { ok: false }, { ok: true, manifest: { id: 'other' } }, new Error('offline')])(
    'preserves the original failed task when rollback is not verified: %j', async (result) => {
      if (result instanceof Error) mocks.restore.mockRejectedValueOnce(result)
      else mocks.restore.mockResolvedValueOnce(result)
      const wrapper = failedOverlay()
      await wrapper.get('button').trigger('click')
      await vi.advanceTimersByTimeAsync(0)
      expect(wrapper.emitted('rollback')).toBeUndefined()
      expect(mocks.go).not.toHaveBeenCalled()
      expect(wrapper.text()).toContain('abc123456789')
      expect(wrapper.text()).toContain('未确认')
      wrapper.unmount()
    },
  )

  it('holds an unknown rollback for inspection without reissuing it after timeout', async () => {
    const late = deferred<unknown>()
    mocks.restore.mockReturnValueOnce(late.promise)
    const wrapper = failedOverlay()
    await wrapper.get('button').trigger('click')
    await vi.advanceTimersByTimeAsync(30_000)
    expect(mocks.restore.mock.calls[0][2].aborted).toBe(true)
    expect(wrapper.text()).toContain('未确认')
    expect(wrapper.text()).not.toContain('回滚中')
    await wrapper.get('button').trigger('click')
    late.resolve({ ok: true, manifest: { id: 'original-mod' } })
    await vi.advanceTimersByTimeAsync(0)
    expect(mocks.restore).toHaveBeenCalledOnce()
    expect(wrapper.emitted('rollback')).toBeUndefined()
    expect(mocks.go).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('ignores a late restore receipt after switching to a different session', async () => {
    const late = deferred<unknown>()
    mocks.restore.mockReturnValueOnce(late.promise)
    const wrapper = failedOverlay()
    await wrapper.get('button').trigger('click')
    useAgentStore().orchestrationSession = { sessionId: 'next', status: 'running', steps: [] }
    late.resolve({ ok: true, manifest: { id: 'original-mod' } })
    await vi.advanceTimersByTimeAsync(0)
    expect(wrapper.emitted('rollback')).toBeUndefined()
    expect(mocks.go).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it.each(['account', 'close', 'unmount'])('never reloads after leaving the rollback view via %s', async (action) => {
    const late = deferred<unknown>()
    mocks.restore.mockReturnValueOnce(late.promise)
    const wrapper = failedOverlay()
    await wrapper.get('button').trigger('click')
    if (action === 'unmount') wrapper.unmount()
    else if (action === 'account') invalidate('account')
    else await wrapper.get('.butler-overlay__btn--close').trigger('click')
    late.resolve({ ok: true, manifest: { id: 'original-mod' } })
    await vi.advanceTimersByTimeAsync(0)
    expect(mocks.go).not.toHaveBeenCalled()
    if (action !== 'unmount') wrapper.unmount()
  })

  it.each([['workflow', 'abc123456789'], ['mod', 'bad-id']])('hides rollback for invalid references', (target, snap) => {
    useAgentStore().orchestrationSession = {
      sessionId: 'A-session', steps: [], status: 'error',
      artifact: { target_type: target, target_id: 'original-mod', snapshot: { snap_id: snap } },
    }
    const wrapper = mount(ButlerProgressOverlay)
    expect(wrapper.text()).not.toContain('回滚到快照')
    expect(mocks.restore).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('refreshes exactly once on the matching manifest receipt', async () => {
    mocks.restore.mockResolvedValueOnce({ ok: true, manifest: { id: 'original-mod' } })
    const wrapper = failedOverlay()
    await wrapper.get('button').trigger('click')
    await vi.advanceTimersByTimeAsync(0)
    expect(wrapper.emitted('rollback')).toHaveLength(1)
    expect(mocks.go).toHaveBeenCalledExactlyOnceWith(0)
    wrapper.unmount()
  })

  it('keeps explicit policy rejection distinct from a missing receipt', async () => {
    mocks.start.mockRejectedValueOnce(new ApiError('当前自主等级不允许此工具', 409))
    expect(await useButlerOrchestrator().start('build')).toEqual({ ok: false, error: '当前自主等级不允许此工具' })
    expect(mocks.read).not.toHaveBeenCalled()
  })

  it('offers recheck without rollback and discards a pending refresh on session change', async () => {
    const store = useAgentStore()
    store.orchestrationSession = {
      sessionId: 'A-session', steps: [], status: 'unconfirmed',
      artifact: { snapshot: { snap_id: 'old' }, target_id: 'mod' },
    }
    const wrapper = mount(ButlerProgressOverlay)
    expect(wrapper.text()).toContain('A-session')
    expect(wrapper.text()).not.toContain('回滚到快照')
    await wrapper.get('button').trigger('click')
    await vi.advanceTimersByTimeAsync(0)
    expect(mocks.read).toHaveBeenCalledExactlyOnceWith('A-session', expect.any(AbortSignal))
    expect(mocks.start).not.toHaveBeenCalled()
    expect(store.orchestrationSession.status).toBe('done')
    store.clearMessages()
    await vi.advanceTimersByTimeAsync(1500)
    expect(wrapper.emitted('done')).toBeUndefined()
    wrapper.unmount()
  })

  it('does not resubmit a start that never returns a receipt', async () => {
    mocks.start.mockReturnValueOnce(new Promise(() => {}))
    const settled = vi.fn()
    void useButlerOrchestrator().start('build').then(settled)
    await vi.advanceTimersByTimeAsync(30_000)
    expect(settled).toHaveBeenCalledWith(expect.objectContaining({ ok: false, unconfirmed: true }))
    expect(mocks.start).toHaveBeenCalledOnce()
    expect(mocks.read).not.toHaveBeenCalled()
    expect(useAgentStore().mode).not.toBe('orchestrating')
  })

  it('releases a stalled overlay and allows one read-only recheck of the same session', async () => {
    const stuck = deferred<unknown>()
    mocks.read.mockReturnValueOnce(stuck.promise).mockRejectedValueOnce(new Error('offline')).mockRejectedValueOnce(new Error('offline'))
    const orch = useButlerOrchestrator()
    const store = useAgentStore()
    await orch.start('build')
    await vi.advanceTimersByTimeAsync(16_000)
    expect(store.orchestrationSession?.status).toBe('unconfirmed')
    expect(mocks.read).toHaveBeenCalledTimes(3)
    orch.recheck()
    orch.recheck()
    await vi.advanceTimersByTimeAsync(0)
    stuck.resolve({ id: 'A-session', user_id: 11, status: 'error', steps: [] })
    await vi.advanceTimersByTimeAsync(0)
    expect(store.orchestrationSession?.status).toBe('done')
    expect(mocks.start).toHaveBeenCalledOnce()
    expect(mocks.read.mock.calls.map(([id]) => id)).toEqual(Array(4).fill('A-session'))
    expect(vi.getTimerCount()).toBe(0)
  })

  it('never refreshes from a foreign receipt and stops after a conversation change', async () => {
    mocks.read.mockResolvedValue({ id: 'other', user_id: 22, status: 'done', steps: [] })
    const orch = useButlerOrchestrator()
    await orch.start('build')
    await vi.advanceTimersByTimeAsync(4000)
    expect(useAgentStore().orchestrationSession?.status).toBe('unconfirmed')
    invalidate('stop')
    orch.recheck()
    expect(useAgentStore().orchestrationSession).toBeNull()
    expect(mocks.read).toHaveBeenCalledTimes(3)
  })

  it('limits foreground waiting even when every poll still reports running', async () => {
    mocks.read.mockResolvedValue({ id: 'A-session', user_id: 11, status: 'running', steps: [] })
    await useButlerOrchestrator().start('build')
    await vi.advanceTimersByTimeAsync(122_000)
    expect(useAgentStore().orchestrationSession?.status).toBe('unconfirmed')
    expect(vi.getTimerCount()).toBe(0)
  })

  it.each(['account', 'clear', 'stop'] as const)('late POST after %s cannot publish or poll the old session', async (kind) => {
    const reply = deferred<{ session_id: string; status: string }>()
    mocks.start.mockReturnValueOnce(reply.promise)
    const store = useAgentStore()
    const pending = useButlerOrchestrator().start('private A brief', 'original-scope')
    invalidate(kind)
    reply.resolve({ session_id: 'A-session', status: 'running' })
    const result = await pending
    await vi.advanceTimersByTimeAsync(0)
    expect(result.ok).toBe(false)
    expect(result.sessionId).toBe('A-session')
    expect(result.error).toContain('尚未确认')
    expect(mocks.start).toHaveBeenCalledExactlyOnceWith({
      target_type: 'mod', target_id: 'original-mod', brief: 'private A brief', scope: 'original-scope',
    }, expect.any(AbortSignal))
    expect(mocks.read).not.toHaveBeenCalled()
    expect(store.orchestrationSession).toBeNull()
    expect(store.mode).toBe('idle')
  })

  it.each(['account', 'clear', 'stop'] as const)('late poll after %s cannot overwrite another session or poll again', async (kind) => {
    const reply = deferred<{ id: string; user_id: number; status: string; steps: []; artifact: { mod_id: string } }>()
    mocks.read.mockReturnValueOnce(reply.promise)
    const store = useAgentStore()
    await useButlerOrchestrator().start('private A brief')
    expect(mocks.read).toHaveBeenCalledExactlyOnceWith('A-session', expect.any(AbortSignal))
    invalidate(kind)
    store.orchestrationSession = { sessionId: 'new-session', status: 'running', steps: [] }
    store.setMode('thinking')
    reply.resolve({ id: 'A-session', user_id: 11, status: 'running', steps: [], artifact: { mod_id: 'A-private-artifact' } })
    await vi.advanceTimersByTimeAsync(1200)
    expect(mocks.read).toHaveBeenCalledTimes(1)
    expect(store.orchestrationSession).toEqual({ sessionId: 'new-session', status: 'running', steps: [] })
    expect(store.mode).toBe('thinking')
    expect(mocks.go).not.toHaveBeenCalled()
  })

  it('does not issue another poll after the conversation changes during the retry delay', async () => {
    mocks.read.mockResolvedValueOnce({ id: 'A-session', user_id: 11, status: 'running', steps: [] })
    const store = useAgentStore()
    await useButlerOrchestrator().start('private A brief')
    await vi.advanceTimersByTimeAsync(0)
    expect(store.orchestrationSession?.sessionId).toBe('A-session')
    store.clearMessages()
    await vi.advanceTimersByTimeAsync(1200)
    expect(mocks.read).toHaveBeenCalledTimes(1)
    expect(mocks.start).toHaveBeenCalledTimes(1)
  })

  it('keeps the original session and monotonic steps for the current owner', async () => {
    mocks.read
      .mockResolvedValueOnce({ id: 'A-session', user_id: 11, status: 'running', steps: [{ id: 'build', label: 'Build', status: 'done', message: 'built' }] })
      .mockResolvedValueOnce({ id: 'A-session', user_id: 11, status: 'done', steps: [{ id: 'build', label: 'Build', status: 'pending', message: 'old' }], artifact: { mod_id: 'new-mod' } })
    const store = useAgentStore()
    expect(await useButlerOrchestrator().start('build it')).toEqual({ ok: true })
    await vi.advanceTimersByTimeAsync(1200)
    expect(mocks.start).toHaveBeenCalledTimes(1)
    expect(mocks.read.mock.calls.map(([id]) => id)).toEqual(['A-session', 'A-session'])
    expect(store.orchestrationSession).toMatchObject({
      sessionId: 'A-session', status: 'done', artifact: { mod_id: 'new-mod' }, steps: [{ id: 'build', status: 'done' }],
    })
    expect(store.mode).toBe('idle')
  })
})
