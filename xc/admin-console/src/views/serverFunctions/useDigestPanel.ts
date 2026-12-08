import { computed, ref, type Ref } from 'vue'
import { api } from '@/api'
import { MARKET_BASE_URL } from '@/constants/topology'

/** 每日摘要行：模板/逻辑实际消费 ``id`` / ``recipients`` / ``body_html`` / ``body_text``，其余字段保持开放。 */
export interface DigestRow {
  [key: string]: unknown
  id: number
  recipients?: string[]
  body_html?: string
  body_text?: string
}

/** digest-identity 接口响应信封（后端 ``{ data: { digest_api_base, code } }``）。 */
interface DigestIdentityEnvelope {
  data?: { digest_api_base?: unknown; code?: unknown } | null
}

/** 每日摘要列表接口响应信封（兼容 data / records / data.items 数种后端形状）。 */
interface DigestListEnvelope {
  success?: boolean
  message?: unknown
  data?: unknown
  records?: unknown
}

/** 每日摘要详情接口响应信封。 */
interface DigestDetailEnvelope {
  success?: boolean
  message?: unknown
  data?: DigestRow | null
}

type TabKey = 'modules' | 'digests'

/** 每日摘要存档 + 身份码徽章域逻辑（自 ServerFunctionsView.vue 拆出，行为零变更）。 */
export function useDigestPanel(activeTab: Ref<TabKey>) {
  const digestRecords = ref<DigestRow[]>([])
  const digestDetail = ref<DigestRow | null>(null)
  const selectedDigestId = ref<number | null>(null)
  const digestLoading = ref(false)
  const digestDetailLoading = ref(false)
  const digestError = ref('')
  const digestDetailError = ref('')
  const digestLastSynced = ref('')
  const DIGEST_POLL_INTERVAL_MS = 5 * 60 * 1000
  let digestPollTimer = 0
  let polling = false
  let disposed = false
  let listGeneration = 0
  let detailGeneration = 0
  let detailController: AbortController | null = null
  const pendingReads = new Set<AbortController>()
  // One bounded opportunity for the existing 30s server-side remote fallback.
  const DIGEST_READ_TIMEOUT_MS = 35_000

  async function readDigest<T>(path: string, params: Record<string, number> = {}, controller = new AbortController()): Promise<T> {
    if (disposed) throw new Error('摘要页面已关闭')
    pendingReads.add(controller)
    const timer = setTimeout(() => controller.abort(), DIGEST_READ_TIMEOUT_MS)
    let rejectAbort!: () => void
    const aborted = new Promise<never>((_, reject) => {
      rejectAbort = () => reject(new Error('摘要读取超时或已取消，请重试'))
      controller.signal.addEventListener('abort', rejectAbort, { once: true })
    })
    try {
      return await Promise.race([
        aborted,
        api.get<T>(path, params, { timeoutMs: DIGEST_READ_TIMEOUT_MS, retry: false, quiet: true, signal: controller.signal }),
      ])
    } finally {
      clearTimeout(timer)
      controller.signal.removeEventListener('abort', rejectAbort)
      pendingReads.delete(controller)
    }
  }
  const CACHE_KEY = 'xcmax_digest_identity_code'
  const CACHE_TTL_MS = 36 * 60 * 60 * 1000

  /** FHD 在 digest-identity 的 data 中注入，与 XCAGI_MARKET_BASE_URL 一致 */
  const digestApiBase = ref('')

  function readCachedIdentityCode(): string {
    try {
      const raw = localStorage.getItem(CACHE_KEY)
      if (!raw) return ''
      const obj = JSON.parse(raw)
      if (!obj?.code || !obj?.ts) return ''
      if (Date.now() - obj.ts > CACHE_TTL_MS) {
        localStorage.removeItem(CACHE_KEY)
        return ''
      }
      return obj.code
    } catch {
      return ''
    }
  }

  function writeCachedIdentityCode(code: string) {
    try {
      localStorage.setItem(CACHE_KEY, JSON.stringify({ code, ts: Date.now() }))
    } catch { /* quota exceeded etc. */ }
  }

  /** 服务端无有效身份码时清掉本地缓存，避免页眉仍显示过期码、与解锁/空摘要列表不一致。 */
  function clearDigestIdentityCache() {
    try {
      localStorage.removeItem(CACHE_KEY)
    } catch {
      /* ignore */
    }
    latestIdentityCode.value = ''
    digestApiBase.value = ''
  }

  const latestIdentityCode = ref(readCachedIdentityCode())
  const identityCopied = ref(false)
  let identityCopiedTimer = 0

  const marketWebFromDigest = computed(() => MARKET_BASE_URL)

  const identityBadgeTitle = computed(() =>
    `管理员摘要校验码；请在公网市场 ${MARKET_BASE_URL} 提交。内部签发 API：${digestApiBase.value || '未知'}`,
  )

  function extractDigestIdentityCode(html: string): string {
    const m = html.match(/身份校验码[\s\S]*?<code[^>]*>([0-9A-Fa-f]{6})<\/code>/i)
    return m ? String(m[1]).toUpperCase() : ''
  }

  /** 与 MODstore ``digest_identity`` 模块一致：优先走同源接口，旧服务器再解析 HTML。 */
  async function syncDigestIdentityBadge(generation: number, fallbackHtml?: () => Promise<string>) {
    const isCurrent = () => !disposed && generation === listGeneration
    let digestIdentityApiOk = false
    try {
      const res = await readDigest<DigestIdentityEnvelope>('/api/xcmax/admin/digest-identity')
      if (!isCurrent()) return
      digestIdentityApiOk = true
      const d = res?.data && typeof res.data === 'object' ? res.data : null
      if (d && d.digest_api_base != null) {
        digestApiBase.value = String(d.digest_api_base).trim()
      }
      const c = d?.code ? String(d.code).trim().toUpperCase() : ''
      if (c.length === 6 && /^[0-9A-F]{6}$/.test(c)) {
        latestIdentityCode.value = c
        writeCachedIdentityCode(c)
        return
      }
    } catch {
      /* 远端未提供 digest-identity 时由 HTML 后备 */
    }
    if (!isCurrent()) return
    if (fallbackHtml && (digestIdentityApiOk || !latestIdentityCode.value)) {
      const html = await fallbackHtml().catch(() => '')
      if (!isCurrent()) return
      const code = extractDigestIdentityCode(html)
      if (code) {
        digestApiBase.value = ''
        latestIdentityCode.value = code
        writeCachedIdentityCode(code)
        return
      }
    }
    // 接口已成功但无有效码：清掉旧缓存（否则页眉长期显示与「暂无摘要」矛盾的过期身份码）
    if (digestIdentityApiOk) {
      clearDigestIdentityCache()
    }
  }

  function copyIdentityCode() {
    const code = latestIdentityCode.value
    if (!code) return
    const done = () => {
      identityCopied.value = true
      window.clearTimeout(identityCopiedTimer)
      identityCopiedTimer = window.setTimeout(() => {
        identityCopied.value = false
      }, 1500)
    }
    const w = navigator.clipboard?.writeText
    if (typeof w === 'function') {
      void w.call(navigator.clipboard, code).then(done).catch(fallbackCopyPlainText)
      return
    }
    fallbackCopyPlainText()

    function fallbackCopyPlainText() {
      try {
        const ta = document.createElement('textarea')
        ta.value = code
        ta.setAttribute('readonly', '')
        ta.style.position = 'fixed'
        ta.style.left = '-9999px'
        ta.style.top = '0'
        document.body.appendChild(ta)
        ta.focus()
        ta.select()
        const ok = document.execCommand('copy')
        document.body.removeChild(ta)
        if (ok) done()
      } catch {
        /* 非 HTTPS / 无剪贴板权限时静默失败 */
      }
    }
  }

  function normalizeDigestListPayload(res: DigestListEnvelope | DigestRow[] | null): DigestRow[] {
    if (Array.isArray(res)) {
      const arr = res as DigestRow[] & Partial<DigestListEnvelope>
      if (Array.isArray(arr.data)) return arr.data
      if (Array.isArray(arr.records)) return arr.records
      return res
    }
    if (Array.isArray(res?.data)) return res.data
    if (Array.isArray(res?.records)) return res.records
    const data = res?.data
    if (data && typeof data === 'object' && Array.isArray((data as { items?: unknown }).items)) {
      return (data as { items: DigestRow[] }).items
    }
    return []
  }

  async function readDetail(id: number, controller?: AbortController): Promise<DigestRow> {
    const res = await readDigest<DigestDetailEnvelope>(`/api/xcmax/admin/daily-digests/${id}`, {}, controller)
    const row = res?.data
    if (res?.success === false || !row || typeof row !== 'object' || Number(row.id) !== id) {
      throw new Error(String(res?.message || '未取得该摘要全文，请重试'))
    }
    return row
  }

  async function loadDigestRecords() {
    if (disposed || digestLoading.value) return
    const generation = ++listGeneration
    digestLoading.value = true
    digestError.value = ''
    try {
      const res = await readDigest<DigestListEnvelope>('/api/xcmax/admin/daily-digests', { limit: 30 })
      if (disposed || generation !== listGeneration) return
      if (res && typeof res === 'object' && res.success === false) {
        throw new Error(String(res.message || '读取每日摘要失败'))
      }
      const rows = normalizeDigestListPayload(res)
      digestRecords.value = rows
      digestLastSynced.value = new Date().toLocaleTimeString()
      if (!rows.length) {
        detailGeneration++
        detailController?.abort()
        detailController = null
        selectedDigestId.value = null
        digestDetail.value = null
        digestDetailLoading.value = false
        digestDetailError.value = ''
        void syncDigestIdentityBadge(generation)
        return
      }
      const latestId = Number(rows[0].id)
      const selectedId = selectedDigestId.value
      const selectedStillExists = selectedId !== null && rows.some(row => Number(row.id) === selectedId)
      const wantedId = selectedStillExists && selectedId !== null ? selectedId : latestId
      // Identity lookup must not block the selected article.
      const detailRead = (!selectedStillExists || (!digestDetail.value && !digestDetailLoading.value))
        ? selectDigest(wantedId)
        : null
      void syncDigestIdentityBadge(generation, async () => {
        if (disposed || generation !== listGeneration) return ''
        if (!Number.isSafeInteger(latestId) || latestId <= 0) return ''
        if (wantedId === latestId && detailRead) {
          const row = await detailRead
          return row?.body_html || ''
        }
        if (digestDetail.value && Number(digestDetail.value.id) === latestId) {
          return digestDetail.value.body_html || ''
        }
        return (await readDetail(latestId)).body_html || ''
      })
    } catch (e) {
      if (disposed || generation !== listGeneration) return
      digestError.value = e instanceof Error ? e.message : String(e)
      void syncDigestIdentityBadge(generation)
    } finally {
      if (!disposed && generation === listGeneration) digestLoading.value = false
    }
  }

  async function selectDigest(rawId: number): Promise<DigestRow | null> {
    const id = Number(rawId)
    if (disposed || !Number.isSafeInteger(id) || id <= 0) return null
    const generation = ++detailGeneration
    detailController?.abort()
    const controller = new AbortController()
    detailController = controller
    selectedDigestId.value = id
    digestDetail.value = null
    digestDetailLoading.value = true
    digestDetailError.value = ''
    try {
      const row = await readDetail(id, controller)
      if (disposed || generation !== detailGeneration) return null
      digestDetail.value = row
      return row
    } catch (e) {
      if (!disposed && generation === detailGeneration) {
        digestDetailError.value = e instanceof Error ? e.message : String(e)
      }
      return null
    } finally {
      if (!disposed && generation === detailGeneration) {
        digestDetailLoading.value = false
        detailController = null
      }
    }
  }

  function stopDigestPolling() {
    polling = false
    if (digestPollTimer) {
      window.clearTimeout(digestPollTimer)
      digestPollTimer = 0
    }
  }

  function scheduleDigestPoll() {
    if (!polling || disposed) return
    digestPollTimer = window.setTimeout(async () => {
      digestPollTimer = 0
      if (activeTab.value === 'digests') await loadDigestRecords()
      scheduleDigestPoll()
    }, DIGEST_POLL_INTERVAL_MS)
  }

  function startDigestPolling() {
    stopDigestPolling()
    polling = true
    scheduleDigestPoll()
  }

  function disposeDigestPanel() {
    disposed = true
    stopDigestPolling()
    for (const controller of pendingReads) controller.abort()
    if (identityCopiedTimer) window.clearTimeout(identityCopiedTimer)
  }

  return {
    digestRecords,
    digestDetail,
    selectedDigestId,
    digestLoading,
    digestDetailLoading,
    digestError,
    digestDetailError,
    digestLastSynced,
    digestApiBase,
    latestIdentityCode,
    identityCopied,
    marketWebFromDigest,
    identityBadgeTitle,
    copyIdentityCode,
    loadDigestRecords,
    selectDigest,
    stopDigestPolling,
    startDigestPolling,
    disposeDigestPanel,
  }
}
