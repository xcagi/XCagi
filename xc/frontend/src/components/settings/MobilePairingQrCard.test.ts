import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'

vi.mock('qrcode', () => ({
  default: {
    toDataURL: vi.fn(async () => 'data:image/png;base64,fakeqr'),
  },
}))

const mockApiFetch = vi.fn()
vi.mock('@/utils/apiBase', () => ({
  apiFetch: (...args: unknown[]) => mockApiFetch(...args),
}))

const mockLoadDesktopPairingPayload = vi.fn()
vi.mock('@/api/mobilePairing', () => ({
  applyDevProxyReachablePort: (payload: Record<string, unknown>) => payload,
  buildPairingQrText: () => 'qr-text',
  fetchHostDiscoverHint: vi.fn().mockResolvedValue({ api_port: 5000 }),
  issueMobilePairing: vi.fn().mockResolvedValue({
    host: '127.0.0.1',
    port: 5000,
    nonce: 'n1',
    shortCode: '123456',
    exp: Math.floor(Date.now() / 1000) + 300,
    qr_json: { kind: 'xcagi_relay_pairing', relay_id: 'relay-1', code: '123456' },
  }),
  loadDesktopPairingPayload: (...args: unknown[]) => mockLoadDesktopPairingPayload(...args),
  resolvePairingHost: () => '127.0.0.1',
  resolveReachablePairingPort: (port: number) => port,
}))

import QRCode from 'qrcode'
import { fetchHostDiscoverHint, issueMobilePairing } from '@/api/mobilePairing'
import MobilePairingQrCard from './MobilePairingQrCard.vue'
enableAutoUnmount(afterEach)

function jsonRes(body: unknown, ok = true) {
  return { ok, json: async () => body } as Response
}

describe('MobilePairingQrCard.vue', () => {
  afterEach(() => vi.unstubAllGlobals())
  beforeEach(() => {
    mockApiFetch.mockReset()
    mockLoadDesktopPairingPayload.mockReset()
    mockLoadDesktopPairingPayload.mockResolvedValue(null) // 走 issueMobilePairing 兜底分支
  })

  it('shows a loading status before the pairing-status request resolves', async () => {
    mockApiFetch.mockReturnValue(new Promise(() => {})) // never resolves during assertion
    const wrapper = mount(MobilePairingQrCard)
    await flushPromises()
    expect(wrapper.text()).toContain('正在查询连接状态…')
  })

  it('shows "尚未绑定手机" hint when not paired', async () => {
    mockApiFetch.mockResolvedValue(jsonRes({ paired: false, mobileUsername: '', lastRelaySyncAt: 0 }))
    const wrapper = mount(MobilePairingQrCard)
    await flushPromises()
    expect(wrapper.text()).toContain('尚未绑定手机')
    expect(wrapper.find('.mobile-pairing__status--pending').exists()).toBe(true)
  })

  it('shows connected status with mobile username and "服务器中继正常" when synced recently', async () => {
    const now = Math.floor(Date.now() / 1000)
    mockApiFetch.mockResolvedValue(jsonRes({ paired: true, mobileUsername: '李雷', lastRelaySyncAt: now - 5 }))
    const wrapper = mount(MobilePairingQrCard)
    await flushPromises()
    expect(wrapper.text()).toContain('已连接：李雷 的手机')
    expect(wrapper.text()).toContain('服务器中继正常')
    expect(wrapper.find('.mobile-pairing__status--connected').exists()).toBe(true)
  })

  it('shows stale-sync warning when last sync is old', async () => {
    const now = Math.floor(Date.now() / 1000)
    mockApiFetch.mockResolvedValue(jsonRes({ paired: true, mobileUsername: '王五', lastRelaySyncAt: now - 20 * 60 }))
    const wrapper = mount(MobilePairingQrCard)
    await flushPromises()
    expect(wrapper.text()).toContain('中继暂时不通')
    expect(wrapper.find('.mobile-pairing__status--stale').exists()).toBe(true)
  })

  it('falls back to pending state when the status request fails', async () => {
    mockApiFetch.mockRejectedValue(new Error('network error'))
    const wrapper = mount(MobilePairingQrCard)
    await flushPromises()
    expect(wrapper.text()).toContain('尚未绑定手机')
  })

  it('renders the relay QR code, device code and countdown after pairing succeeds', async () => {
    const wrapper = mount(MobilePairingQrCard)
    await flushPromises()
    // 桌面 IPC 缺省时，后端签发的云中继码仍可在 UI 显示。
    expect(wrapper.find('img.mobile-pairing__qr').attributes('src')).toBe('data:image/png;base64,fakeqr')
    expect(wrapper.find('.mobile-pairing__code-value').text()).toBe('123456')
    expect(wrapper.find('.mobile-pairing__countdown').text()).toContain('秒')
  })

  it('prefers the relay pairing code from qr_json when present', async () => {
    mockLoadDesktopPairingPayload.mockResolvedValue({
      host: '127.0.0.1',
      port: 5000,
      nonce: 'n-desktop',
      shortCode: '000000',
      exp: Math.floor(Date.now() / 1000) + 300,
      qr_json: { kind: 'xcagi_relay_pairing', code: '654321' },
    })
    const wrapper = mount(MobilePairingQrCard)
    await flushPromises()
    expect(wrapper.find('.mobile-pairing__code-value').text()).toBe('654321')
  })

  it('does not advertise a LAN-only code when cloud registration failed', async () => {
    vi.stubGlobal('xcagiDesktop', {})
    mockLoadDesktopPairingPayload.mockResolvedValue({
      host: '192.168.10.8',
      port: 17500,
      nonce: 'lan-nonce',
      shortCode: '111111',
      exp: Math.floor(Date.now() / 1000) + 300,
      qr_json: { kind: 'xcagi_pairing', code: '111111' },
    })
    const wrapper = mount(MobilePairingQrCard)
    await flushPromises()
    expect(wrapper.find('.mobile-pairing__code-value').exists()).toBe(false)
    expect(wrapper.find('img.mobile-pairing__qr').exists()).toBe(false)
    expect(wrapper.text()).toContain('无法生成二维码')
  })

  it('copies the pairing code to the clipboard and shows the toast', async () => {
    const writeText = vi.fn(async () => undefined)
    Object.assign(navigator, { clipboard: { writeText } })
    const wrapper = mount(MobilePairingQrCard)
    await flushPromises()
    await wrapper.find('.mobile-pairing__copy-code').trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledWith('123456')
    expect(wrapper.find('.mobile-pairing__copy-toast').exists()).toBe(true)
  })

  it.each(['ipc', 'ipc-payload', 'discover', 'issue', 'encode', 'renew'] as const)(
    'ignores an in-flight %s result after unmount',
    async (stage) => {
      vi.useFakeTimers()
      try {
        const payload = {
          nonce: 'n1', host: 'example.test', port: 5000, shortCode: '123456',
          exp: Math.floor(Date.now() / 1000) + 20,
          qr_json: { kind: 'xcagi_relay_pairing', relay_id: 'r1', code: '123456' },
        }
        let finish!: () => void
        function pending<T>(value: T) {
          return new Promise<T>(resolve => { finish = () => resolve(value) })
        }
        vi.clearAllMocks()
        if (stage === 'ipc') mockLoadDesktopPairingPayload.mockReturnValueOnce(pending(null))
        if (stage === 'ipc-payload') mockLoadDesktopPairingPayload.mockReturnValueOnce(pending(payload))
        if (stage === 'discover') vi.mocked(fetchHostDiscoverHint).mockReturnValueOnce(pending({ api_port: 5000 }))
        if (stage === 'issue') vi.mocked(issueMobilePairing).mockReturnValueOnce(pending(payload))
        if (stage === 'encode') vi.mocked(QRCode.toDataURL).mockImplementationOnce(() => pending('data:late'))
        if (stage === 'renew') {
          mockLoadDesktopPairingPayload.mockResolvedValueOnce(payload).mockReturnValueOnce(pending(null))
        }
        const wrapper = mount(MobilePairingQrCard)
        await flushPromises()
        if (stage === 'renew') await vi.advanceTimersByTimeAsync(5000)
        wrapper.unmount()
        finish()
        await flushPromises()
        await vi.advanceTimersByTimeAsync(30_000)
        expect(mockLoadDesktopPairingPayload).toHaveBeenCalledTimes(stage === 'renew' ? 2 : 1)
        expect(issueMobilePairing).toHaveBeenCalledTimes(['issue', 'encode'].includes(stage) ? 1 : 0)
        expect(vi.getTimerCount()).toBe(0)
      } finally {
        vi.useRealTimers()
      }
    },
  )


  it('renews only the newly mounted instance when the previous IPC response is late', async () => {
    vi.useFakeTimers()
    try {
      const payload = () => ({
        nonce: 'n1', host: 'example.test', port: 5000, shortCode: '123456',
        exp: Math.floor(Date.now() / 1000) + 20,
        qr_json: { kind: 'xcagi_relay_pairing', relay_id: 'r1', code: '123456' },
      })
      let finish!: () => void
      const late = new Promise<ReturnType<typeof payload>>(resolve => {
        finish = () => resolve(payload())
      })
      mockLoadDesktopPairingPayload.mockReturnValueOnce(late)
        .mockImplementation(async () => payload())
      const first = mount(MobilePairingQrCard)
      await flushPromises()
      first.unmount()
      const second = mount(MobilePairingQrCard)
      await flushPromises()
      finish()
      await flushPromises()
      await vi.advanceTimersByTimeAsync(5_000)
      expect(mockLoadDesktopPairingPayload).toHaveBeenCalledTimes(3)
      expect(second.find('img.mobile-pairing__qr').exists()).toBe(true)
      second.unmount()
      await vi.advanceTimersByTimeAsync(30_000)
      expect(mockLoadDesktopPairingPayload).toHaveBeenCalledTimes(3)
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it('does not create feedback timers after a pending clipboard write outlives the page', async () => {
    vi.useFakeTimers()
    try {
      let finish!: () => void
      const late = new Promise<void>(resolve => { finish = resolve })
      const writeText = vi.fn(() => late)
      Object.assign(navigator, { clipboard: { writeText } })
      const wrapper = mount(MobilePairingQrCard)
      await flushPromises()
      await wrapper.get('.mobile-pairing__copy-code').trigger('click')
      expect(writeText).toHaveBeenCalledTimes(1)
      wrapper.unmount()
      finish()
      await flushPromises()
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it('clears timers on unmount', async () => {
    const clearIntervalSpy = vi.spyOn(globalThis, 'clearInterval')
    const clearTimeoutSpy = vi.spyOn(globalThis, 'clearTimeout')
    const wrapper = mount(MobilePairingQrCard)
    await flushPromises()
    wrapper.unmount()
    expect(clearIntervalSpy).toHaveBeenCalled()
    expect(clearTimeoutSpy).toHaveBeenCalled()
    clearIntervalSpy.mockRestore()
    clearTimeoutSpy.mockRestore()
  })
  it('copies a relay code through the legacy fallback, expires feedback and renews/polls only while mounted', async () => {
    vi.useFakeTimers()
    const payload = () => ({ nonce: 'relay-nonce', exp: Math.floor(Date.now() / 1000) + 20,
      qr_json: { kind: 'xcagi_relay_pairing', relay_id: 'relay-1', code: '765432' } })
    mockLoadDesktopPairingPayload.mockImplementation(async () => payload())
    mockApiFetch.mockResolvedValue(jsonRes({ paired: true }))
    Object.assign(navigator, { clipboard: { writeText: vi.fn().mockRejectedValue(new Error('denied')) } })
    const oldCopy = document.execCommand
    document.execCommand = vi.fn(() => true)
    const wrapper = mount(MobilePairingQrCard); await flushPromises()
    expect(wrapper.get('.mobile-pairing__status--stale').text()).toContain('已连接手机')
    await wrapper.get('.mobile-pairing__copy-code').trigger('click'); await flushPromises()
    expect(document.execCommand).toHaveBeenCalledWith('copy')
    expect(document.querySelector('textarea')).toBeNull()
    expect(wrapper.find('.mobile-pairing__copy-toast').exists()).toBe(true)
    await vi.advanceTimersByTimeAsync(1500)
    expect(wrapper.find('.mobile-pairing__copy-toast').exists()).toBe(false)
    await vi.advanceTimersByTimeAsync(13_500)
    expect(mockLoadDesktopPairingPayload.mock.calls.length).toBeGreaterThan(1)
    expect(mockApiFetch).toHaveBeenCalledTimes(2)
    wrapper.unmount(); const requests = mockLoadDesktopPairingPayload.mock.calls.length
    await vi.advanceTimersByTimeAsync(30_000)
    expect(mockLoadDesktopPairingPayload).toHaveBeenCalledTimes(requests)
    expect(mockApiFetch).toHaveBeenCalledTimes(2)
    document.execCommand = oldCopy; vi.useRealTimers()
  })

})
