import { beforeEach, afterEach, it, vi, expect } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from '../stores/auth'
import { useAdminDutyState } from '../components/admin/adminDuty/useAdminDutyState'
import { useAdminDutyAllHands } from '../components/admin/adminDuty/useAdminDutyAllHands'
import { askAllHandsSkill } from '../composables/agent/skills/skillAllHandsAsk'
import type { AgentContext } from '../types/agent'

const mocks = vi.hoisted(() => ({ start: vi.fn(), read: vi.fn() }))
vi.mock('../api', () => ({ api: { butlerAllHandsReportStartSession: mocks.start, workbenchGetSession: mocks.read } }))
const context = { userMessage: '全员大会', userId: 11 } as AgentContext
const done = { id: 'm1', user_id: 11, status: 'done', artifact: { all_hands_report: { ok: true, employees: [], summary: { total: 0 } } } }
function admin() {
  const state = useAdminDutyState()
  const actions = useAdminDutyAllHands(state, { togglePanel: vi.fn() } as never, { focusEmployee: vi.fn() })
  return { ...state, ...actions }
}
beforeEach(() => {
  setActivePinia(createPinia())
  useAuthStore().user = { id: 11, username: 'A', is_admin: true }
  vi.useFakeTimers()
  mocks.start.mockReset().mockResolvedValue({ session_id: 'm1' })
  mocks.read.mockReset().mockResolvedValue(done)
})
afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
})

it('stops waiting for an unacknowledged meeting without starting twice', async () => {
  mocks.start.mockReturnValueOnce(new Promise(() => {}))
  const settled = vi.fn()
  void askAllHandsSkill.execute(context).then(settled)
  await vi.advanceTimersByTimeAsync(30_000)
  expect(settled).toHaveBeenCalledWith(expect.objectContaining({ success: false, assistantReply: expect.stringContaining('勿重复') }))
  expect(mocks.start).toHaveBeenCalledOnce()
  expect(mocks.read).not.toHaveBeenCalled()
})

it('does not accept a failed report as a successful answer', async () => {
  mocks.read.mockResolvedValueOnce({ ...done, artifact: { all_hands_report: { ok: false, error: '未取得报告' } } })
  expect(await askAllHandsSkill.execute(context)).toMatchObject({ success: false })
})

it('stops querying after the chat turn ends', async () => {
  const controller = new AbortController()
  mocks.read.mockResolvedValueOnce({ ...done, status: 'running' })
  const result = askAllHandsSkill.execute({ ...context, signal: controller.signal })
  await vi.advanceTimersByTimeAsync(0)
  controller.abort()
  await vi.advanceTimersByTimeAsync(2500)
  expect(mocks.read).toHaveBeenCalledOnce()
  expect(await result).toMatchObject({ success: false })
})

it('limits stalled status reads and only reads the original meeting on recheck', async () => {
  const view = admin()
  mocks.read.mockImplementation(() => new Promise(() => {}))
  await view.runAllHands()
  await vi.advanceTimersByTimeAsync(41_000)
  expect(view.allHandsBusy.value).toBe(false)
  expect(view.allHandsError.value).toContain('核对')
  expect(mocks.read).toHaveBeenCalledTimes(3)
  mocks.read.mockResolvedValue(done)
  await view.runAllHands({ recheck: true })
  await vi.advanceTimersByTimeAsync(0)
  expect(view.allHandsReport.value?.ok).toBe(true)
  expect(mocks.start).toHaveBeenCalledOnce()
  expect(mocks.read.mock.calls.map(([id]) => id)).toEqual(Array(4).fill('m1'))
  expect(vi.getTimerCount()).toBe(0)
})

it('ignores a late result after the panel stops polling', async () => {
  const view = admin()
  let resolve!: (value: unknown) => void
  mocks.read.mockReturnValueOnce(
    new Promise((r) => {
      resolve = r
    }),
  )
  await view.runAllHands()
  view.stopAllHandsPolling()
  resolve(done)
  await vi.advanceTimersByTimeAsync(0)
  expect(view.allHandsReport.value).toBeNull()
})

it('never applies the report after a change of account', async () => {
  const view = admin()
  mocks.read.mockResolvedValueOnce({ ...done, status: 'running' })
  await view.runAllHands()
  await vi.advanceTimersByTimeAsync(0)
  useAuthStore().user = { id: 22, username: 'B', is_admin: true }
  await vi.advanceTimersByTimeAsync(2500)
  expect(mocks.read).toHaveBeenCalledOnce()
  expect(view.allHandsReport.value).toBeNull()
})

it('never uses a different meeting receipt, even when it is marked done', async () => {
  mocks.read.mockResolvedValueOnce({ ...done, id: 'm2' })
  expect(await askAllHandsSkill.execute(context)).toMatchObject({ success: false })
  mocks.read.mockResolvedValueOnce({ ...done, user_id: 22 })
  expect(await askAllHandsSkill.execute(context)).toMatchObject({ success: false })
})

it('releases an ongoing report after five minutes without generating another one', async () => {
  const view = admin()
  mocks.read.mockResolvedValue({ ...done, status: 'running' })
  await view.runAllHands()
  await vi.advanceTimersByTimeAsync(300_000)
  expect(view.allHandsBusy.value).toBe(false)
  expect(view.allHandsSessionId.value).toBe('m1')
  expect(mocks.start).toHaveBeenCalledOnce()
  expect(vi.getTimerCount()).toBe(0)
})

it.each(['start', 'read', 'delay'])('releases the chat immediately when stopped during %s', async (phase) => {
  const controller = new AbortController()
  const stalled = phase === 'start' ? mocks.start : mocks.read
  if (phase === 'delay') mocks.read.mockResolvedValueOnce({ ...done, status: 'running' })
  else stalled.mockReturnValueOnce(new Promise(() => {}))
  const settled = vi.fn()
  void askAllHandsSkill.execute({ ...context, signal: controller.signal }).then(settled)
  await vi.advanceTimersByTimeAsync(0)
  expect(settled).not.toHaveBeenCalled()
  controller.abort()
  await vi.advanceTimersByTimeAsync(0)
  expect(settled).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ success: false }))
  if (phase !== 'delay') expect(stalled.mock.calls[0][1].aborted).toBe(true)
  expect(vi.getTimerCount()).toBe(0)
  await vi.advanceTimersByTimeAsync(31_000)
  expect(mocks.start).toHaveBeenCalledOnce()
  expect(mocks.read).toHaveBeenCalledTimes(phase === 'start' ? 0 : 1)
})

it('keeps the original meeting reference on an empty response', async () => {
  mocks.read.mockResolvedValueOnce(null)
  expect(await askAllHandsSkill.execute(context)).toMatchObject({
    success: false,
    assistantReply: expect.stringContaining('原会议 m1'),
  })
  expect(mocks.start).toHaveBeenCalledOnce()
})
