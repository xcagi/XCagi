import { beforeEach, describe, expect, it, vi } from 'vitest'
import { usageReported, lookupControlRequest, readFleet, readTask, submitControlTask } from './macControl'

const fetchMock = vi.hoisted(() => vi.fn())
vi.mock('@/utils/apiBase', () => ({ apiFetch: fetchMock }))

describe('Mac control management contract', () => {
  beforeEach(() => fetchMock.mockReset())
  it('keeps the request identity on retries through the existing employee endpoint', async () => {
    fetchMock.mockResolvedValue({ ok: true, json: async () => ({ success: true, task: { id: 'same-task' } }) })
    await submitControlTask('inspect', 'stable-key', 'mac', 'review')
    await submitControlTask('inspect', 'stable-key', 'mac', 'review')
    expect(fetchMock.mock.calls[0]).toEqual(fetchMock.mock.calls[1])
    expect(fetchMock.mock.calls[0][0]).toBe('/api/admin/codex-super-employee/messages')
    const payload = JSON.parse(fetchMock.mock.calls[0][1].body)
    expect(payload.durable_request.request_key).toBe('stable-key')
    expect(payload.durable_request.auto_merge).toBeUndefined()
  })
  it('only reads a task or explicit absence for the same original request', async () => {
    for (const task of [{ id: 'original', state: 'queued', request: { message: 'x' }, execution: {}, delivery: {} }, null]) {
      fetchMock.mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, request_key: 'a & b/key', task }) })
      expect(await lookupControlRequest('a & b/key')).toEqual(task)
    }
    for (const [url, options] of fetchMock.mock.calls) {
      expect(url).toBe('/api/xcmax/admin/mac-control/task-requests?request_key=a+%26+b%2Fkey')
      expect(options.method).toBe('GET')
    }
  })
  it.each([
    { success: false, request_key: 'original', task: { id: 'other' } },
    { success: true, request_key: 'other-key', task: null },
    { success: true, request_key: 'original' },
    { success: true, request_key: 'original', task: { id: ' ' } },
  ])('rejects an unverified readback', async receipt => {
    fetchMock.mockResolvedValueOnce({ ok: true, json: async () => receipt })
    await expect(lookupControlRequest('original')).rejects.toThrow()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
  it('does not show an authentication failure as an empty healthy fleet', async () => {
    fetchMock.mockResolvedValue({ ok: false, status: 401, json: async () => ({ detail: 'login required' }) })
    await expect(readFleet()).rejects.toThrow('login required')
  })
  it('reads either cursor through the original endpoint and keeps the observation abort signal', async () => {
    fetchMock.mockResolvedValue({ ok: true, json: async () => ({ task: {}, events: [] }) })
    const controller = new AbortController()
    await readTask('task / id', 200, controller.signal)
    await readTask('task / id', 0, controller.signal, 201)
    await readTask('task / id', 200, controller.signal, undefined, 1)
    expect(fetchMock.mock.calls).toEqual([
      ['/api/xcmax/admin/mac-control/tasks/task%20%2F%20id?after=200', { signal: controller.signal }],
      ['/api/xcmax/admin/mac-control/tasks/task%20%2F%20id?before=201', { signal: controller.signal }],
      ['/api/xcmax/admin/mac-control/tasks/task%20%2F%20id?after=200&event_limit=1', { signal: controller.signal }],
    ])
  })
})

it('reads only events from the current ticket installation and signed version', () => {
  const key = 'a'.repeat(64)
  const install = { receipt_id: key + ':installed', stage: 'installed', version: '1', package_sha256: 'b'.repeat(64), verified: false }
  const used = { ...install, receipt_id: key + ':first_used', stage: 'first_used' }
  expect(usageReported(install, [install, used], 'first_used')).toBe(true)
  for (const other of [{ ...used, version: '2' }, { ...used, receipt_id: 'c'.repeat(64) + ':first_used' },
    { ...used, package_sha256: 'd'.repeat(64) }, { ...used, stage: 'opened' }]) {
    expect(usageReported(install, [install, other], 'first_used')).toBe(false)
  }
  expect(usageReported(install, [install], 'opened')).toBe(false)
})
