import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { setRuntimeTenantStorageScopeInput } from '@/utils/tenantStorageScopeRuntime'
import { useXcmaxSync } from './useXcmaxSync'

class TestEventSource {
  static instances: TestEventSource[] = []
  url: string
  onerror: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  close = vi.fn()
  constructor(url: string) {
    this.url = url
    TestEventSource.instances.push(this)
  }
}

describe('xcmax sync reconnect cap', () => {
  beforeEach(() => {
    localStorage.clear()
    setRuntimeTenantStorageScopeInput({ localUserId: 7, tenantId: 11 })
  })
  afterEach(() => {
    useXcmaxSync().stop()
    setRuntimeTenantStorageScopeInput(null)
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('keeps the replacement stream active when the previous connection finishes late', () => {
    vi.useFakeTimers()
    TestEventSource.instances = []
    vi.stubGlobal('EventSource', TestEventSource)
    const sync = useXcmaxSync()
    sync.start()
    const first = TestEventSource.instances[0]
    sync.stop()
    sync.start()
    const active = TestEventSource.instances[1]
    const heartbeat = (cursor: number) => new MessageEvent('message', {
      data: JSON.stringify({ type: 'heartbeat', cursor }),
    })
    active.onmessage?.(heartbeat(22))
    first.onmessage?.(heartbeat(11))
    first.onerror?.(new Event('error'))
    vi.advanceTimersByTime(3_000)

    expect(active.close).not.toHaveBeenCalled()
    expect(sync.readCursor()).toBe(22)
    expect(TestEventSource.instances).toHaveLength(2)
  })

  it('resumes each active account from its own cursor and ignores the legacy node position', () => {
    vi.useFakeTimers()
    TestEventSource.instances = []
    vi.stubGlobal('EventSource', TestEventSource)
    localStorage.setItem('xcmax_sync_cursor', '900')
    const sync = useXcmaxSync()
    sync.start()
    const first = TestEventSource.instances[0]
    expect(first.url).toContain('since_cursor=0')
    first.onmessage?.(new MessageEvent('message', { data: '{"type":"heartbeat","cursor":12}' }))
    setRuntimeTenantStorageScopeInput({ localUserId: 8, tenantId: 11 })
    expect(TestEventSource.instances.at(-1)?.url).toContain('since_cursor=0')
    first.onmessage?.(new MessageEvent('message', { data: '{"type":"heartbeat","cursor":55}' }))
    expect(sync.readCursor()).toBe(0)
    setRuntimeTenantStorageScopeInput({ localUserId: 7, tenantId: 11 })
    expect(TestEventSource.instances.at(-1)?.url).toContain('since_cursor=12')
  })

  it('uses the selected backend and resets an unverified in-memory cursor on stop', () => {
    vi.useFakeTimers()
    TestEventSource.instances = []
    vi.stubGlobal('EventSource', TestEventSource)
    vi.stubGlobal('__XCMAX_API_BASE__', '/first-host')
    const sync = useXcmaxSync()
    sync.start()
    const first = TestEventSource.instances[0]
    first.onmessage?.(new MessageEvent('message', { data: '{"type":"heartbeat","cursor":12}' }))
    vi.stubGlobal('__XCMAX_API_BASE__', '/second-host')
    sync.start()
    expect(TestEventSource.instances.at(-1)?.url).toBe('/second-host/api/xcmax/sync/stream?since_cursor=0&view=account')
    setRuntimeTenantStorageScopeInput(null)
    TestEventSource.instances.at(-1)?.onmessage?.(new MessageEvent('message', { data: '{"type":"heartbeat","cursor":4}' }))
    expect(sync.readCursor()).toBe(4)
    sync.stop()
    expect(sync.readCursor()).toBe(0)
  })

  it('stops scheduling after the reconnect budget is spent', () => {
    vi.useFakeTimers()
    TestEventSource.instances = []
    vi.stubGlobal('EventSource', TestEventSource)
    const sync = useXcmaxSync()
    sync.start()
    for (let i = 0; i < 12; i += 1) {
      const current = TestEventSource.instances.at(-1)
      expect(current).toBeTruthy()
      current?.onerror?.(new Event('error'))
      vi.advanceTimersByTime(30_000)
    }
    const capped = TestEventSource.instances.length
    TestEventSource.instances.at(-1)?.onerror?.(new Event('error'))
    vi.advanceTimersByTime(30_000)
    expect(TestEventSource.instances.length).toBe(capped)
    expect(capped).toBe(13)
  })
})
