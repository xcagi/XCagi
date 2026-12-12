import { afterEach, describe, expect, it, vi } from 'vitest'
import api from './core'
import agentRunsApi from './agentRuns'
import { noteTransportSuccess } from '@/utils/networkStability'

vi.mock('@/utils/apiBase', () => ({ getApiBase: () => '' }))
vi.mock('@/utils/erpDomainPaths', () => ({ resolveErpApiPathWhenReady: async (path: string) => path }))
vi.mock('@/utils/clientShell', () => ({ clientShellRequestHeaders: () => ({}) }))
vi.mock('@/utils/adminConsoleUrl', () => ({ isAdminConsoleSpa: () => false }))
vi.mock('@/utils/productReadAccountScope', () => ({ productReadAccountEpoch: { value: 0 } }))

function success() {
  return new Response('{"success":true}', { status: 200, headers: { 'content-type': 'application/json' } })
}
function requestId(fetcher: ReturnType<typeof vi.fn>, index = 0) {
  return new Headers(fetcher.mock.calls[index][1].headers).get('x-request-id')
}
afterEach(() => {
  noteTransportSuccess()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('public API transport fault and correlation contract', () => {
  it('stops waiting for a stalled control response body without replaying the POST', async () => {
    vi.useFakeTimers()
    try {
      const response = success()
      let finish!: (value: unknown) => void
      const decode = vi.spyOn(response, 'json').mockReturnValue(new Promise(resolve => { finish = resolve }))
      const fetcher = vi.fn().mockResolvedValue(response)
      vi.stubGlobal('fetch', fetcher)
      const pending = expect(agentRunsApi.cancelRun('run-1')).rejects.toThrow('勿重复提交')
      await vi.advanceTimersByTimeAsync(14_999)
      expect(decode).toHaveBeenCalledOnce()
      const init = fetcher.mock.calls[0][1]
      expect(init.method).toBe('POST')
      expect(init.signal.aborted).toBe(false)
      await vi.advanceTimersByTimeAsync(1)
      await pending
      expect(init.signal.aborted).toBe(true)
      finish({ success: true, data: { run_id: 'run-1', status: 'cancelled' } })
      await vi.advanceTimersByTimeAsync(30_000)
      expect(fetcher).toHaveBeenCalledOnce()
    } finally {
      vi.useRealTimers()
    }
  })

  it('retries a failed read once and returns only the recovered server result', async () => {
    const fetcher = vi.fn().mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValueOnce(success())
    vi.stubGlobal('fetch', fetcher)
    await expect(api.get('/api/health', {}, { quiet: true })).resolves.toEqual({ success: true })
    expect(fetcher).toHaveBeenCalledTimes(2)
    expect(requestId(fetcher, 0)).toBeTruthy()
    expect(requestId(fetcher, 1)).toBeTruthy()
  })

  it('does not replay an ambiguous write automatically, including a repeated user submission', async () => {
    const fetcher = vi.fn().mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValueOnce(success())
    vi.stubGlobal('fetch', fetcher)
    const options = { idempotencyKey: 'fault-contract-ambiguous-write', sideEffect: true, quiet: true }
    const payload = { value: 1 }
    await expect(api.post('/api/fault-contract/write', payload, options)).rejects.toMatchObject({ status: 0 })
    expect(fetcher).toHaveBeenCalledTimes(1)
    await expect(api.post('/api/fault-contract/write', payload, options)).rejects.toThrow('结果未知')
    expect(fetcher).toHaveBeenCalledTimes(1)
    await expect(api.post('/api/fault-contract/write', payload, { ...options, confirmUnknownRetry: true })).resolves.toEqual({ success: true })
    expect(fetcher).toHaveBeenCalledTimes(2)
    for (const [, init] of fetcher.mock.calls) {
      expect(new Headers(init.headers).get('idempotency-key')).toBe(options.idempotencyKey)
    }
  })

  it('reports timeout as failure and retains the actual attempted request ID', async () => {
    const fetcher = vi.fn((_url, init: RequestInit) => new Promise<Response>((_resolve, reject) => {
      const abort = () => reject(new DOMException('aborted', 'AbortError'))
      if (init.signal?.aborted) abort()
      else init.signal?.addEventListener('abort', abort, { once: true })
    }))
    vi.stubGlobal('fetch', fetcher)
    const result = api.get('/api/health', {}, { timeoutMs: 20, retry: false, quiet: true })
    const failure = await result.catch(error => error)
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(requestId(fetcher)).toBeTruthy()
    expect(failure).toMatchObject({ name: 'ApiError', status: 0, requestId: requestId(fetcher), data: { stability: { kind: 'timeout', success: false } } })
  })

  it.each([
    ['task detail', () => agentRunsApi.getTask('task-1')],
    ['task runtime', () => agentRunsApi.getTaskRuntime()],
  ] as const)('ends a stalled %s read so the workspace can offer recovery', async (_name, read) => {
    vi.useFakeTimers()
    try {
      const fetcher = vi.fn((_url, init: RequestInit) => new Promise<Response>((_resolve, reject) => {
        init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')), { once: true })
      }))
      vi.stubGlobal('fetch', fetcher)
      const rejected = vi.fn()
      const request = read().catch(rejected)
      await vi.advanceTimersByTimeAsync(30_000)
      expect(fetcher).toHaveBeenCalledTimes(1)
      expect(rejected.mock.calls[0]?.[0]).toMatchObject({ status: 0, data: { stability: { kind: 'timeout', success: false } } })
      await request
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps a definitive authorization error correlated without replaying it', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response('{"message":"denied"}', { status: 403, headers: { 'content-type': 'application/json' } }))
    vi.stubGlobal('fetch', fetcher)
    const failure = await api.get('/api/health', {}, { headers: { 'x-request-id': 'explicit-trace' }, quiet: true }).catch(error => error)
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(requestId(fetcher)).toBe('explicit-trace')
    expect(failure).toMatchObject({ name: 'ApiError', status: 403, requestId: 'explicit-trace', data: { message: 'denied' } })
  })
})
