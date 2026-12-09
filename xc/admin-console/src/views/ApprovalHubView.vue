<template>
  <main class="approval-hub-view page-content admin-screen" id="view-autonomy-approval-hub">
    <header class="page-header">
      <div><h2>产品问题工单审批</h2></div>
      <div class="header-actions">
        <span v-if="updatedAt" class="updated-at">更新于 {{ formatTime(updatedAt) }}</span>
        <button class="btn btn-secondary" :disabled="loading" @click="refresh()">{{ loading ? '刷新中…' : '刷新工单' }}</button>
      </div>
    </header>
    <p v-if="error" class="banner-error">工单刷新失败：{{ error }}</p>
    <section v-if="!orders.length && !error" class="panel admin-card empty">{{ loading ? '正在读取共享工单…' : '当前没有共享工单' }}</section>
    <div class="admin-pane" tabindex="0" aria-label="待审批工单">
    <details v-for="item in orders" :key="item.wo_id" class="panel admin-card work-order" @toggle="onToggleOrder(item, $event)">
      <summary class="panel-head"><strong>{{ item.wo_id }}</strong><span>{{ item.context?.actual || item.reason || '待查看' }}</span><span class="risk">{{ workOrderLabel(item.status) }}</span></summary>
      <dl class="facts">
        <dt>客户 / 租户</dt><dd>{{ item.context?.customer_user_id || item.context?.tenant_id || '—' }}</dd>
        <dt>客户实例</dt><dd>{{ item.context?.client_instance_id || '—' }}</dd>
        <dt>版本 / Git SHA</dt><dd>{{ item.context?.product_version || '—' }} · {{ item.context?.git_sha || '—' }}</dd>
        <dt>平台</dt><dd>{{ item.context?.platform || '—' }}</dd>
        <dt>客户问题 / 实际</dt><dd>{{ item.context?.actual || item.reason || '—' }}</dd>
        <dt>预期</dt><dd>{{ item.context?.expected || '—' }}</dd>
        <dt>支持包 SHA256</dt><dd>{{ item.context?.support_bundle_sha256 || '—' }}</dd>
        <dt>闸门</dt><dd>{{ Object.entries(item.gates || {}).map(([k, v]) => `${k}: ${v}`).join(' · ') || '暂无收据' }}</dd>
      </dl>
      <details><summary>工单证据、诊断、PR、CI 与时间线</summary><pre class="payload">{{ JSON.stringify(item, null, 2) }}</pre></details>
      <div v-if="ticketIdOf(item)" class="ticket-trail">
        <div class="drawer-actions">
          <button class="btn btn-secondary" :disabled="trails[item.wo_id]?.loading" @click="loadTrail(item)">{{ trails[item.wo_id]?.ticket ? '刷新客户工单' : `查看客户工单 #${ticketIdOf(item)}` }}</button>
          <button v-if="obj(trails[item.wo_id]?.ticket?.evidence).support_bundle_base64" class="btn btn-secondary" @click="downloadBundle(item)">下载支持包（先校验 SHA256）</button>
          <span v-if="trails[item.wo_id]?.ticket" class="muted">{{ trails[item.wo_id]?.ticket?.ticket_no }} · {{ trails[item.wo_id]?.ticket?.lifecycle_label || statusLabel(trails[item.wo_id]?.ticket?.status) }}</span>
        </div>
        <p v-if="trails[item.wo_id]?.error" class="banner-error">{{ trails[item.wo_id]?.error }}</p>
        <pre v-if="trails[item.wo_id]?.ticket?.summary" class="payload" aria-label="客户问题完整正文">{{ trails[item.wo_id]?.ticket?.summary }}</pre>
        <section v-if="trails[item.wo_id]?.overview" aria-label="审批后实际执行进度">
          <dl class="facts"><dt>当前卡点 / 责任方</dt><dd>{{ trails[item.wo_id].overview!.blocker }} · {{ trails[item.wo_id].overview!.responsible }}</dd><dt>下一步</dt><dd>{{ trails[item.wo_id].overview!.next }}</dd><dt>交付与客户确认</dt><dd>{{ trails[item.wo_id].overview!.release }} · {{ trails[item.wo_id].overview!.customer }}</dd></dl>
          <ul class="execution-receipts"><li v-for="receipt in trails[item.wo_id].overview!.receipts" :key="receipt.key">{{ receipt.role }} · {{ receipt.taskId }} · {{ receipt.badge.label }} · 领取：{{ receipt.claim }} · 执行：{{ receipt.execution }}</li></ul>
          <p v-if="!trails[item.wo_id].overview!.receipts.length" class="muted">尚未返回可核验的派发与执行凭证。</p>
        </section>
        <p v-else-if="trails[item.wo_id]?.ticket" class="muted">未返回执行证据；签字或工单状态不能证明员工已领取、执行或完成。</p>
        <ol class="timeline"><li v-for="(row, index) in timelineOf(item)" :key="index"><time>{{ formatTime(row.at) }}</time>{{ row.label }}</li></ol>
      </div>
      <div v-if="item.can_decide" class="drawer-actions">
        <button class="btn btn-primary" :disabled="acting" @click="decide(item, 'approved')">批准</button>
        <button class="btn btn-danger" :disabled="acting" @click="decide(item, 'rejected')">拒绝</button>
        <button class="btn btn-secondary" :disabled="acting" @click="decide(item, 'held')">暂缓</button>
      </div>
      <p v-else class="muted">决策锁定：必须同一工单已有 RED、GREEN 和 OWNER_INSTANCE_VERIFIED 收据。</p>
    </details>
    </div>
  </main>
</template>

<script lang="ts">
export default { name: 'ApprovalHubView' }
</script>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { statusLabel } from '../utils/statusLabel'
import { executionOverview, workOrderLabel } from '../utils/customerServiceTicketFormat'
import { xcmaxAdminApi, type OwnerWorkOrder } from '@/api/xcmaxAdmin'
import { appAlert, appPrompt } from '@/utils/appDialog'

type Trail = { loading: boolean; error: string; ticket?: Record<string, unknown>; audits: Record<string, unknown>[]; overview: ReturnType<typeof executionOverview> }
const AUDIT_LABELS: Record<string, string> = {
  ticket_created: '客服工单已创建', issue_intake: '客户工单已受理', employee_progress: 'AI 员工回写处理结果',
  customer_issue_resolved: '客户确认已解决', customer_issue_reopen: '客户重新打开工单',
}
const orders = ref<OwnerWorkOrder[]>([])
const trails = ref<Record<string, Trail>>({})
const expandedOrders = new Set<string>()
const trailVersions = new Map<string, number>()
const MAX_TRAIL_CONCURRENCY = 3
const loading = ref(false)
const acting = ref(false)
const error = ref('')
const updatedAt = ref('')
let refreshVersion = 0
let unmounted = false
let timer: ReturnType<typeof setInterval> | undefined

function obj(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? value as Record<string, unknown> : {}
}

function eventFields(row: Record<string, unknown>) {
  return { ...obj(row.ref), ...row }
}

function ticketIdOf(item: OwnerWorkOrder) {
  for (const row of item.history || []) {
    const fields = eventFields(row)
    const id = Number(fields.customer_ticket_id || obj(fields.evidence).customer_ticket_id || 0)
    if (id > 0) return id
  }
  return 0
}

function eventTime(value: unknown) {
  const text = String(value || '')
  return Date.parse(/(Z|[+-]\d\d:?\d\d)$/.test(text) ? text : `${text}Z`)
}

function timelineOf(item: OwnerWorkOrder) {
  const rows = (item.history || []).map((row) => {
    const fields = eventFields(row)
    const label = row.event === 'gate' ? `闸门 ${fields.gate}：${fields.gate_status}`
      : row.event === 'transition' ? `工单状态 ${row.from || '—'} → ${row.to}` : '共享工单已创建'
    return { at: eventTime(row.at), label: row.note ? `${label}（${row.note}）` : label }
  })
  for (const audit of trails.value[item.wo_id]?.audits || []) {
    const note = obj(audit.detail).note
    const label = AUDIT_LABELS[String(audit.event_type)] || String(audit.event_type)
    rows.push({ at: eventTime(audit.created_at), label: note ? `${label}：${note}` : label })
  }
  return rows.sort((a, b) => (a.at || 0) - (b.at || 0))
}

function onToggleOrder(item: OwnerWorkOrder, event: Event) {
  const el = event.currentTarget as HTMLDetailsElement | null
  if (!el) return
  if (el.open) {
    expandedOrders.add(item.wo_id)
    if (trails.value[item.wo_id] && ticketIdOf(item)) {
      void loadTrail(item, false)
    }
  } else {
    expandedOrders.delete(item.wo_id)
  }
}

async function runWithConcurrency<T>(items: T[], limit: number, worker: (item: T) => Promise<void>) {
  if (!items.length) return
  let nextIndex = 0
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (nextIndex < items.length) {
      const current = items[nextIndex++]
      await worker(current)
    }
  })
  await Promise.all(workers)
}

async function loadTrail(item: OwnerWorkOrder, force = false) {
  if (unmounted) return
  if (!force && trails.value[item.wo_id]?.loading) return
  const reqVersion = (trailVersions.get(item.wo_id) || 0) + 1
  trailVersions.set(item.wo_id, reqVersion)
  const existing = trails.value[item.wo_id]
  trails.value[item.wo_id] = {
    loading: true,
    error: '',
    ticket: existing?.ticket,
    audits: existing?.audits || [],
    overview: existing?.overview ?? null,
  }
  const trail = trails.value[item.wo_id]
  try {
    const result = await xcmaxAdminApi.fetchCustomerTicket(ticketIdOf(item))
    if (unmounted || trailVersions.get(item.wo_id) !== reqVersion) return
    trail.ticket = obj(result.ticket)
    trail.overview = executionOverview(result.execution_overview)
    trail.audits = Array.isArray(result.audit_logs) ? result.audit_logs : []
  } catch (cause: unknown) {
    if (unmounted || trailVersions.get(item.wo_id) !== reqVersion) return
    trail.error = cause instanceof Error ? cause.message : String(cause)
  } finally {
    if (!unmounted && trailVersions.get(item.wo_id) === reqVersion) {
      trail.loading = false
    }
  }
}

async function downloadBundle(item: OwnerWorkOrder) {
  const trail = trails.value[item.wo_id]
  const evidence = obj(trail.ticket?.evidence)
  try {
    const bytes = Uint8Array.from(atob(String(evidence.support_bundle_base64 || '')), (char) => char.charCodeAt(0))
    const hash = new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', bytes))
    const digest = Array.from(hash, (byte) => byte.toString(16).padStart(2, '0')).join('')
    const collected = (item.history || []).map((row) => obj(eventFields(row).evidence).support_bundle_sha256).filter(Boolean)
    if (digest !== evidence.support_bundle_sha256 || (collected.length && !collected.includes(digest))) {
      throw new Error(`实际 ${digest}`)
    }
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([bytes], { type: 'application/zip' }))
    link.download = `support-bundle-${trail.ticket?.ticket_no || ticketIdOf(item)}.zip`
    link.click()
    URL.revokeObjectURL(link.href)
  } catch (cause: unknown) {
    trail.error = `支持包 SHA256 校验失败，已阻止下载（${cause instanceof Error ? cause.message : String(cause)}）`
  }
}

function formatTime(value: unknown) {
  const date = new Date(typeof value === 'number' ? value : String(value || ''))
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString()
}

async function refresh(force = false) {
  if (unmounted || (loading.value && !force)) return
  const version = ++refreshVersion
  loading.value = true
  try {
    const result = await xcmaxAdminApi.fetchOwnerWorkOrders()
    if (unmounted || version !== refreshVersion) return
    if (!Array.isArray(result?.items)) throw new Error('共享工单响应不完整')
    orders.value = result.items
    const activeOrderIds = new Set(orders.value.map(item => item.wo_id))
    for (const id of Array.from(expandedOrders)) {
      if (!activeOrderIds.has(id)) expandedOrders.delete(id)
    }
    const expandedToRefresh = orders.value.filter(
      item => expandedOrders.has(item.wo_id) && Boolean(trails.value[item.wo_id]) && ticketIdOf(item) > 0,
    )
    await runWithConcurrency(expandedToRefresh, MAX_TRAIL_CONCURRENCY, item => loadTrail(item, force))
    if (unmounted || version !== refreshVersion) return
    error.value = ''
    updatedAt.value = new Date().toISOString()
  } catch (cause: unknown) {
    if (unmounted || version !== refreshVersion) return
    orders.value = []
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally { if (!unmounted && version === refreshVersion) loading.value = false }
}

async function decide(item: OwnerWorkOrder, decision: 'approved' | 'rejected' | 'held') {
  if (!item.can_decide || acting.value) return
  acting.value = true
  try {
    const note = decision === 'approved' ? '' : await appPrompt(decision === 'held' ? '暂缓说明（可选）' : '拒绝原因（可选）', '')
    if (note === null) return
    const result = await xcmaxAdminApi.decideOwnerWorkOrder(item.wo_id, decision, note)
    await Promise.all([
      refresh(true),
      appAlert(`工单 ${item.wo_id} 已记录为 ${result.decision}，操作人 ${result.actor}`),
    ])
  } catch (cause: unknown) {
    await appAlert(cause instanceof Error ? cause.message : String(cause))
  } finally { acting.value = false }
}

onMounted(() => { void refresh(); timer = setInterval(() => { if (document.visibilityState === 'visible') void refresh() }, 30_000) })
onBeforeUnmount(() => { unmounted = true; refreshVersion += 1; if (timer) clearInterval(timer) })
</script>

<style scoped src="./ApprovalHubView.css"></style>
