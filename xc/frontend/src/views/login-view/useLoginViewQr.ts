import QRCode from 'qrcode'
import { useI18n } from 'vue-i18n'
import { ApiError } from '@/api'
import { authApi } from '@/api/auth'
import type { LoginViewState } from './useLoginViewState'

// One QR generation owns its timer, cancellation and in-flight poll.
export function useLoginViewQr(
  state: LoginViewState,
  options: { completeLoginSuccess: (raw: Record<string, unknown>) => Promise<void> },
) {
  const { t } = useI18n()
  const { accountKind, errorMessage, qrDataUrl, qrPollTimer, qrExpiresAt, qrNow, qrId, qrPollSecret } = state
  const { completeLoginSuccess } = options
  let cycle: { controller: AbortController; polling: boolean } | null = null

  function stopQrPoll() {
    const previous = cycle
    cycle = null
    if (qrPollTimer.value != null) {
      window.clearInterval(qrPollTimer.value)
      qrPollTimer.value = null
    }
    previous?.controller.abort()
  }

  async function startQrLogin() {
    stopQrPoll()
    const current = { controller: new AbortController(), polling: false }
    cycle = current
    errorMessage.value = ''
    qrDataUrl.value = ''
    qrId.value = ''
    qrPollSecret.value = ''
    qrExpiresAt.value = 0
    try {
      const res = await authApi.issueAuthQr(navigator.userAgent.slice(0, 120), accountKind.value, { signal: current.controller.signal })
      if (cycle !== current) return
      const data = (res as { data?: Record<string, unknown> }).data ?? (res as unknown as Record<string, unknown>)
      const id = String(data.qr_id || '')
      const qrAccountKind = String(data.account_kind || accountKind.value || 'enterprise')
      const payload = `xcagi://auth-qr?qr_id=${encodeURIComponent(id)}` + `&account_kind=${encodeURIComponent(qrAccountKind)}`
      const image = await QRCode.toDataURL(payload, { width: 220, margin: 1 })
      if (cycle !== current) return
      qrId.value = id
      qrPollSecret.value = String(data.poll_secret || '')
      qrNow.value = Math.floor(Date.now() / 1000)
      qrExpiresAt.value = Number(data.expires_at || 0)
      qrDataUrl.value = image
      qrPollTimer.value = window.setInterval(() => {
        if (cycle === current) void pollQrStatus()
      }, 2000)
    } catch (error: unknown) {
      if (cycle !== current) return
      stopQrPoll()
      errorMessage.value = error instanceof ApiError ? error.message : t('login.errQrGenerateFailed')
    }
  }

  async function pollQrStatus() {
    if (qrPollTimer.value == null || !qrId.value || !qrPollSecret.value) return
    const current = cycle
    if (!current) return
    qrNow.value = Math.floor(Date.now() / 1000)
    if (current.polling) return
    if (qrExpiresAt.value <= Math.floor(Date.now() / 1000)) {
      stopQrPoll()
      errorMessage.value = t('login.errQrExpired')
      return
    }
    current.polling = true
    try {
      const res = await authApi.pollAuthQr(qrId.value, qrPollSecret.value, { signal: current.controller.signal })
      if (cycle !== current) return
      const data = (res as { data?: Record<string, unknown> }).data || {}
      // The server checks expiry when consuming the nonce. Its same-generation
      // session receipt remains valid if transport or clock skew crosses local expiry.
      if (data.status === 'confirmed' && typeof data.session_id === 'string' && data.session_id.trim()) {
        stopQrPoll()
        await completeLoginSuccess({ success: true, ...data } as Record<string, unknown>)
      } else if (qrExpiresAt.value <= Math.floor(Date.now() / 1000)) {
        stopQrPoll()
        errorMessage.value = t('login.errQrExpired')
      } else if (data.status === 'expired') {
        stopQrPoll()
        errorMessage.value = t('login.errQrExpiredRetry')
      }
    } catch {
      /* ignore transient poll errors; the next tick may try again */
    } finally {
      current.polling = false
    }
  }

  return { stopQrPoll, startQrLogin, pollQrStatus }
}
