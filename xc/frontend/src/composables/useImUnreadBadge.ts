import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { fetchImUnreadTotal } from '@/api/im'
import { XCMAX_SYNC_IM_MESSAGE_EVENT, XCMAX_SYNC_IM_READ_EVENT } from '@/composables/useXcmaxSync'
import { isAdminConsoleSpa } from '@/utils/adminConsoleUrl'
import { captureAuthSession, getAuthSessionEpoch } from '@/utils/authSessionCache'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'

const imUnreadTotal = ref(0)
let loggedOut = false

function isPublicRoute(name: unknown): boolean {
  const n = String(name || '')
  return n === 'login' || n.startsWith('login-') || n === 'lan-gate' || n === 'product-onboarding'
}

export function useImUnreadBadge() {
  const route = useRoute()
  let pollTimer: ReturnType<typeof setInterval> | null = null
  let pending: Promise<void> | null = null
  let queued = false
  let disposed = false
  let controller: AbortController | null = null

  function stopPolling(): void {
    if (pollTimer) clearInterval(pollTimer)
    pollTimer = null
  }

  function canRead(): boolean {
    return !disposed && !loggedOut && !isPublicRoute(route.name) && !isAdminConsoleSpa()
  }

  async function setDesktopBadge(total: number): Promise<void> {
    try {
      await window.xcagiDesktop?.setBadge?.(total)
    } catch {
      /* ignore */
    }
  }

  function retireRead(): void {
    queued = false
    controller?.abort()
    imUnreadTotal.value = 0
    void setDesktopBadge(0)
  }

  function onLoggedOut(): void {
    loggedOut = true
    retireRead()
    stopPolling()
  }

  function refreshImUnreadTotal(): Promise<void> {
    if (!canRead()) {
      if (!disposed) retireRead()
      return Promise.resolve()
    }
    queued = true
    if (pending) return pending
    // Coalesce the current burst; while a read is active, remember only one trailing refresh.
    pending = Promise.resolve().then(async () => {
      try {
        while (queued && canRead()) {
          queued = false
          const sessionCurrent = captureAuthSession()
          const read = controller = new AbortController()
          const total = await fetchImUnreadTotal(read.signal)
          if (total !== null && !read.signal.aborted && sessionCurrent() && canRead()) {
            imUnreadTotal.value = total
            void setDesktopBadge(total)
          }
          if (controller === read) controller = null
        }
      } finally {
        controller = null
        pending = null
      }
    })
    return pending
  }

  function onSyncImActivity(): void {
    void refreshImUnreadTotal()
  }

  function resumeAfterAuthenticatedRemount(): void {
    // 登录页会卸掉侧栏。重新挂上时路由已经是登录后的页面，看不到 public → private 的变化。
    if (!loggedOut || isPublicRoute(route.name) || isAdminConsoleSpa()) return
    loggedOut = false
  }

  function startPolling(): void {
    if (!pollTimer && canRead()) pollTimer = setInterval(() => void refreshImUnreadTotal(), 30_000)
  }

  watch([getAuthSessionEpoch, productReadAccountEpoch], retireRead, { flush: 'sync' })
  watch(
    () => route.name,
    (name, previous) => {
      if (isPublicRoute(name) || isAdminConsoleSpa()) {
        retireRead()
        stopPolling()
      } else if (isPublicRoute(previous)) {
        loggedOut = false
        void refreshImUnreadTotal()
        startPolling()
      }
    },
    { flush: 'sync' },
  )

  onMounted(() => {
    resumeAfterAuthenticatedRemount()
    void refreshImUnreadTotal()
    startPolling()
    window.addEventListener(XCMAX_SYNC_IM_MESSAGE_EVENT, onSyncImActivity)
    window.addEventListener(XCMAX_SYNC_IM_READ_EVENT, onSyncImActivity)
    window.addEventListener('xcagi:session-unauthorized', onLoggedOut)
  })
  onUnmounted(() => {
    disposed = true
    retireRead()
    stopPolling()
    window.removeEventListener(XCMAX_SYNC_IM_MESSAGE_EVENT, onSyncImActivity)
    window.removeEventListener(XCMAX_SYNC_IM_READ_EVENT, onSyncImActivity)
    window.removeEventListener('xcagi:session-unauthorized', onLoggedOut)
  })

  return { imUnreadTotal, refreshImUnreadTotal }
}
