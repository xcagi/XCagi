import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { api } from '@/api'
import { useDigestPanel } from '../../admin-console/src/views/serverFunctions/useDigestPanel'
vi.mock('@/api', () => ({ api: { get: vi.fn() } }))
it.each(['http://127.0.0.1:8788', 'http://localhost:9999', ''])('opens the public market with internal API %s', (base) => {
  const panel = useDigestPanel(ref('digests'))
  panel.digestApiBase.value = base
  expect(panel.marketWebFromDigest.value).toBe('https://xiu-ci.com/market')
  if (base) expect(panel.identityBadgeTitle.value).not.toContain(`${base}/market`)
})

const get = vi.mocked(api.get)
const detail = (id: number) => ({ success: true, data: { id, body_html: '<p>全文</p>' } })
const never = () => new Promise<never>(() => {})
beforeEach(() => { get.mockReset() })
afterEach(() => { vi.useRealTimers() })

it('loads the latest article without waiting for identity and clears the list spinner', async () => {
  get.mockImplementation((url) => {
    if (url.endsWith('/daily-digests')) return Promise.resolve({ data: [{ id: 12 }] }) as never
    if (url.endsWith('/digest-identity')) return never()
    return Promise.resolve(detail(12)) as never
  })
  const panel = useDigestPanel(ref('digests'))
  try {
    await panel.loadDigestRecords()
    await vi.waitFor(() => expect(panel.digestDetail.value?.id).toBe(12))
    expect(panel.digestLoading.value).toBe(false)
    expect(panel.digestDetailLoading.value).toBe(false)
    expect(get.mock.calls.filter(([url]) => url.endsWith('/daily-digests/12'))).toHaveLength(1)
  } finally {
    panel.disposeDigestPanel()
  }
})

it('ends a never-settling detail read and retries the same selected ID', async () => {
  vi.useFakeTimers()
  get.mockImplementationOnce(never).mockResolvedValueOnce(detail(7))
  const panel = useDigestPanel(ref('digests'))
  try {
    const pending = panel.selectDigest(7)
    expect(panel.digestDetailLoading.value).toBe(true)
    await vi.advanceTimersByTimeAsync(35_000)
    await pending
    expect(panel.digestDetailLoading.value).toBe(false)
    expect(panel.digestDetailError.value).toContain('超时')
    expect(panel.digestDetail.value).toBeNull()
    await panel.selectDigest(7)
    expect(panel.digestDetail.value?.id).toBe(7)
    expect(panel.digestDetailError.value).toBe('')
  } finally {
    panel.disposeDigestPanel()
  }
})

it('discards older selections and refuses mismatched full articles', async () => {
  let finishOld!: (value: ReturnType<typeof detail>) => void
  get.mockImplementationOnce(() => new Promise(resolve => { finishOld = resolve as typeof finishOld }) as never)
    .mockResolvedValueOnce(detail(9)).mockResolvedValueOnce(detail(9))
  const panel = useDigestPanel(ref('digests'))
  try {
    const old = panel.selectDigest(8)
    await panel.selectDigest(9)
    finishOld(detail(8))
    await old
    expect(panel.digestDetail.value?.id).toBe(9)
    expect(panel.digestDetailLoading.value).toBe(false)
    await panel.selectDigest(10)
    expect(panel.digestDetail.value).toBeNull()
    expect(panel.digestDetailError.value).toContain('未取得')
  } finally {
    panel.disposeDigestPanel()
  }
})

it('does not restart polling after disposal while a list read is pending', async () => {
  vi.useFakeTimers()
  get.mockImplementation(never)
  const panel = useDigestPanel(ref('digests'))
  panel.startDigestPolling()
  await vi.advanceTimersByTimeAsync(300_000)
  expect(get).toHaveBeenCalledTimes(1)
  panel.disposeDigestPanel()
  await vi.advanceTimersByTimeAsync(600_000)
  expect(get).toHaveBeenCalledTimes(1)
})

it('uses the already-loaded latest article as the legacy identity fallback without a second detail request', async () => {
  get.mockImplementation((url) => {
    if (url.endsWith('/daily-digests')) return Promise.resolve({ data: [{ id: 12 }] }) as never
    if (url.endsWith('/digest-identity')) return Promise.resolve({ data: {} }) as never
    return Promise.resolve({ data: { id: 12, body_html: '身份校验码<code>ABC123</code>' } }) as never
  })
  const panel = useDigestPanel(ref('digests'))
  try {
    await panel.loadDigestRecords()
    await vi.waitFor(() => expect(panel.latestIdentityCode.value).toBe('ABC123'))
    expect(get.mock.calls.filter(([url]) => url.endsWith('/daily-digests/12'))).toHaveLength(1)
    expect(get.mock.calls.filter(([url]) => url.endsWith('/digest-identity'))).toHaveLength(1)
  } finally {
    panel.disposeDigestPanel()
    try { localStorage.removeItem('xcmax_digest_identity_code') } catch { /* unavailable */ }
  }
})
