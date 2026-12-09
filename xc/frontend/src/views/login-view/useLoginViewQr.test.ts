import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import type { LoginViewState } from './useLoginViewState'
import { useLoginViewQr } from './useLoginViewQr'

const { issue, poll } = vi.hoisted(() => ({ issue: vi.fn(), poll: vi.fn() }))
vi.mock('@/api/auth', () => ({ authApi: { issueAuthQr: issue, pollAuthQr: poll } }))
vi.mock('@/api', () => ({ ApiError: class extends Error {} }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('qrcode', () => ({ default: { toDataURL: async (value: string) => value } }))

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => { resolve = done })
  return { promise, resolve }
}

function fixture() {
  const state = {
    accountKind: ref('enterprise'),
    errorMessage: ref(''),
    qrDataUrl: ref(''),
    qrPollTimer: ref<number | null>(null),
    qrExpiresAt: ref(0),
    qrNow: ref(Math.floor(Date.now() / 1000)),
    qrId: ref(''),
    qrPollSecret: ref(''),
  }
  const completeLoginSuccess = vi.fn(async () => {})
  const qr = useLoginViewQr(state as unknown as LoginViewState, { completeLoginSuccess })
  return { state, qr, completeLoginSuccess }
}

function issued(id = 'test-qr') {
  return { data: { qr_id: id, poll_secret: 'test-secret', expires_at: Math.floor(Date.now() / 1000) + 300 } }
}

describe('QR polling ownership', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    issue.mockReset().mockImplementation(async () => issued())
    poll.mockReset()
  })
  afterEach(() => { vi.clearAllTimers(); vi.useRealTimers() })

  it('does not queue poll requests on slow ticks and permits a later retry', async () => {
    const { qr } = fixture()
    const slow = deferred<{ data: { status: string } }>()
    poll.mockReturnValueOnce(slow.promise).mockRejectedValueOnce(new Error('network'))
    await qr.startQrLogin()
    await vi.advanceTimersByTimeAsync(12000)
    expect(poll).toHaveBeenCalledTimes(1)
    slow.resolve({ data: { status: 'pending' } })
    await Promise.resolve()
    await vi.advanceTimersByTimeAsync(2000)
    expect(poll).toHaveBeenCalledTimes(2)
    qr.stopQrPoll()
  })

  it('cancels the old poll and rejects a late confirmation on refresh', async () => {
    const { qr, state, completeLoginSuccess } = fixture()
    const slow = deferred<{ data: { status: string; session_id: string } }>()
    poll.mockReturnValueOnce(slow.promise).mockResolvedValueOnce({ data: { status: 'confirmed', session_id: 'new-session' } })
    await qr.startQrLogin()
    const previous = qr.pollQrStatus()
    const signal = poll.mock.calls[0][2].signal as AbortSignal
    issue.mockResolvedValueOnce(issued('new-qr'))
    await qr.startQrLogin()
    expect(signal.aborted).toBe(true)
    slow.resolve({ data: { status: 'confirmed', session_id: 'old-session' } })
    await previous
    expect(state.qrId.value).toBe('new-qr')
    expect(completeLoginSuccess).not.toHaveBeenCalled()
    await qr.pollQrStatus()
    await qr.pollQrStatus()
    expect(completeLoginSuccess).toHaveBeenCalledTimes(1)
    expect(state.qrPollTimer.value).toBeNull()
  })

  it('does not accept a consumed session receipt after explicit stop', async () => {
    const { qr, completeLoginSuccess } = fixture()
    const slow = deferred<{ data: { status: string; session_id: string } }>()
    poll.mockReturnValueOnce(slow.promise)
    await qr.startQrLogin()
    const previous = qr.pollQrStatus()
    qr.stopQrPoll()
    expect((poll.mock.calls[0][2].signal as AbortSignal).aborted).toBe(true)
    slow.resolve({ data: { status: 'confirmed', session_id: 'consumed-old-session' } })
    await previous
    expect(completeLoginSuccess).not.toHaveBeenCalled()
  })

  it('does not restore a timer or QR from an issue response after stop', async () => {
    const { qr, state } = fixture()
    const slow = deferred<ReturnType<typeof issued>>()
    issue.mockReturnValueOnce(slow.promise)
    const previous = qr.startQrLogin()
    const signal = issue.mock.calls[0][2].signal as AbortSignal
    qr.stopQrPoll()
    expect(signal.aborted).toBe(true)
    slow.resolve(issued())
    await previous
    expect(state.qrDataUrl.value).toBe('')
    expect(state.qrPollTimer.value).toBeNull()
  })

  it.each([false, true])('accepts the same generation consumed confirmation after local expiry (tick: %s)', async (tick) => {
    const { qr, state, completeLoginSuccess } = fixture()
    const slow = deferred<{ data: { status: string; session_id: string } }>()
    poll.mockReturnValueOnce(slow.promise)
    await qr.startQrLogin()
    const previous = qr.pollQrStatus()
    vi.setSystemTime((state.qrExpiresAt.value + 1) * 1000)
    if (tick) await vi.advanceTimersByTimeAsync(2000)
    expect((poll.mock.calls[0][2].signal as AbortSignal).aborted).toBe(false)
    expect(poll).toHaveBeenCalledTimes(1)
    slow.resolve({ data: { status: 'confirmed', session_id: 'consumed-before-expiry' } })
    await previous
    expect(completeLoginSuccess).toHaveBeenCalledExactlyOnceWith({
      success: true, status: 'confirmed', session_id: 'consumed-before-expiry',
    })
    expect(state.errorMessage.value).toBe('')
    expect(state.qrPollTimer.value).toBeNull()
    await qr.pollQrStatus()
    expect(poll).toHaveBeenCalledTimes(1)
  })

  it('expires a late pending response without manufacturing a login', async () => {
    const { qr, state, completeLoginSuccess } = fixture()
    const slow = deferred<{ data: { status: string } }>()
    poll.mockReturnValueOnce(slow.promise)
    await qr.startQrLogin()
    const previous = qr.pollQrStatus()
    state.qrExpiresAt.value = Math.floor(Date.now() / 1000)
    slow.resolve({ data: { status: 'pending' } })
    await previous
    expect(completeLoginSuccess).not.toHaveBeenCalled()
    expect(state.errorMessage.value).toBe('login.errQrExpired')
    expect(state.qrPollTimer.value).toBeNull()
  })

  it.each([undefined, '', '   ', 42])('does not treat confirmed without a session receipt as login (%s)', async (session_id) => {
    const { qr, completeLoginSuccess } = fixture()
    poll.mockResolvedValueOnce({ data: { status: 'confirmed', session_id } })
    await qr.startQrLogin()
    await qr.pollQrStatus()
    expect(completeLoginSuccess).not.toHaveBeenCalled()
    qr.stopQrPoll()
  })

  it('keeps server expiration authoritative when the client clock is behind', async () => {
    const { qr, state, completeLoginSuccess } = fixture()
    poll.mockResolvedValueOnce({ data: { status: 'expired' } })
    await qr.startQrLogin()
    vi.setSystemTime(Date.now() - 60_000)
    await qr.pollQrStatus()
    expect(completeLoginSuccess).not.toHaveBeenCalled()
    expect(state.errorMessage.value).toBe('login.errQrExpiredRetry')
    expect(state.qrPollTimer.value).toBeNull()
  })

  it('does not start a new poll after local expiration', async () => {
    const { qr, state, completeLoginSuccess } = fixture()
    await qr.startQrLogin()
    vi.setSystemTime(state.qrExpiresAt.value * 1000)
    await qr.pollQrStatus()
    expect(poll).not.toHaveBeenCalled()
    expect(completeLoginSuccess).not.toHaveBeenCalled()
    expect(state.errorMessage.value).toBe('login.errQrExpired')
    expect(state.qrPollTimer.value).toBeNull()
  })
})
