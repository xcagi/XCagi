<template>
  <section class="solution-review" aria-labelledby="solution-review-heading">
    <h3 id="solution-review-heading">咨询方案审批</h3>
    <form class="lookup" @submit.prevent="lookup">
      <label>需求审核码 <input v-model.trim="reference" placeholder="XC-000001" required :disabled="busy" /></label>
      <button :disabled="busy">查看原工单</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-if="record">
      <p v-if="record.reception?.status === 'waiting'">{{ record.reception.message || '等待小X调度和两名员工的接待回执。' }}</p>
      <template v-if="record.reception?.requirements">
        <p>原需求</p><p class="multiline">{{ record.reception.requirements }}</p>
      </template>
      <details v-if="record.reception?.confirmed_questionnaire && Object.keys(record.reception.confirmed_questionnaire).length">
        <summary>客户提交的业务问卷</summary>
        <dl><template v-for="(value, field) in record.reception.confirmed_questionnaire" :key="field">
          <dt>{{ field }}</dt><dd class="multiline">{{ value }}</dd>
        </template></dl>
      </details>
      <template v-if="record.reception?.review">
        <p>生态伙伴评估</p>
        <p class="multiline">{{ record.reception.review.scope }}</p>
        <p>验收条件 · {{ record.reception.review.acceptance }}</p>
        <p>资源依赖 · {{ record.reception.review.dependencies }}</p>
      </template>
      <p v-if="!record.plan && record.reception?.partner_run_id && !record.target?.enterprise_subject_id">
        需要先核验与原需求邮箱对应的市场账号及其企业主体，才可审批。
      </p>
      <form v-if="record.plan?.status !== 'redeemed' && record.reception?.partner_run_id && record.target?.enterprise_subject_id" @submit.prevent="mutate('approve')">
        <p>目标企业 · {{ record.target.enterprise_legal_name }}（{{ record.target.enterprise_subject_id }}，市场账号 #{{ record.target.market_user_id }}）</p>
        <EnterpriseSolutionManifest v-if="record.manifest_draft" :manifest="record.manifest_draft" />
        <p v-else role="status">{{ record.manifest_draft_error || '配置清单暂不可用，请重新查看原工单。' }}</p>
        <label>供客户确认的方案<textarea v-model.trim="summary" rows="3" required maxlength="3000" /></label>
        <label>本次交付范围<textarea v-model.trim="scope" rows="2" required maxlength="3000" /></label>
        <label>已确认报价的定制工单 ID（待报价可留空）<input v-model="quoteTicket" type="number" min="1" step="1" /></label>
        <button :disabled="busy || !record.manifest_draft">{{ record.plan ? '复核清单与报价' : '批准此企业方案' }}</button>
      </form>
      <template v-if="record.plan">
        <p><strong>{{ labels[record.plan.status] || record.plan.status }}</strong> · {{ record.plan.work_order_no }} · {{ record.plan.enterprise_subject_id }}</p>
        <p class="multiline">{{ record.plan.summary }}</p>
        <p class="multiline">交付范围 · {{ record.plan.delivery_scope }}</p>
        <EnterpriseSolutionManifest v-if="record.plan.manifest" :manifest="record.plan.manifest" :receipt="record.plan.configuration_receipt" />
        <p>{{ record.plan.pricing_summary || '报价待确认' }}</p>
        <button v-if="['approved', 'revoked', 'expired'].includes(record.plan.status)" :disabled="busy" @click="mutate('invite')">授权目标账号确认并领取邀请码</button>
        <button v-if="['authorized', 'issued'].includes(record.plan.status)" :disabled="busy" @click="mutate('revoke')">撤销本次开通授权</button>
      </template>
    </template>
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import api from '@/api/core'
import EnterpriseSolutionManifest, { type SolutionManifest, type SolutionReceipt } from '@host/components/EnterpriseSolutionManifest.vue'

type Plan = { approval_digest: string; manifest?: SolutionManifest; configuration_receipt?: SolutionReceipt; status: string; work_order_no: string; enterprise_subject_id: string; summary: string; delivery_scope: string; pricing_status?: string; pricing_summary?: string }
type Review = {
  ok: boolean
  plan: Plan | null
  manifest_draft?: SolutionManifest | null
  manifest_draft_error?: string
  target?: { market_user_id: number; enterprise_subject_id: string; enterprise_legal_name: string }
  reception?: {
    status?: string; message?: string; requirements?: string; confirmed_questionnaire?: Record<string, string>; partner_run_id?: string
    review?: { scope?: string; acceptance?: string; dependencies?: string }
  }
}
const labels: Record<string, string> = { awaiting_quote_review: '原报价有变，请重新核对并审批', approved: '已批准，待授权', authorized: '已授权，待客户确认', issued: '客户已领取，待桌面核销', expired: '邀请码已过期', revoked: '开通授权已撤销', redeemed: '已核销' }
const reference = ref('')
const record = ref<Review | null>(null)
const activeId = ref(0)
const busy = ref(false)
const error = ref('')
const summary = ref('')
const scope = ref('')
const quoteTicket = ref<number | string>('')
const base = '/api/xcmax/market-proxy/enterprise-solutions/admin/'
watch(reference, () => {
  activeId.value = 0
  record.value = null
  error.value = ''
  summary.value = scope.value = ''
  quoteTicket.value = ''
}, { flush: 'sync' })

async function lookup() {
  const original = reference.value
  const match = /^XC-(\d+)$/i.exec(reference.value)
  const id = match ? Number(match[1]) : 0
  record.value = null
  if (!Number.isSafeInteger(id) || id < 1) { error.value = '请输入有效的需求审核码。'; return }
  busy.value = true
  error.value = ''
  try {
    const result = await api.get<Review>(base + id)
    if (reference.value !== original) return
    if (!result?.ok) throw new Error('未能读回原工单。')
    record.value = result
    activeId.value = id
    scope.value = result.plan?.delivery_scope || result.reception?.review?.scope || ''
    summary.value = result.plan?.summary || ''
  } catch (cause) { error.value = cause instanceof Error ? cause.message : '读取原工单失败。' }
  finally { busy.value = false }
}

const route = useRoute()
watch(() => route.query.solution, code => {
  if (typeof code !== 'string' || !/^XC-\d+$/i.test(code)) return
  reference.value = code
  void lookup()
}, { immediate: true })

async function mutate(action: 'approve' | 'invite' | 'revoke') {
  if (busy.value || !activeId.value || !record.value) return
  error.value = ''
  busy.value = true
  const id = activeId.value
  if (action === 'approve' && !record.value.manifest_draft) { busy.value = false; return }
  const body = action === 'approve' ? {
    approved: true, market_user_id: record.value.target?.market_user_id,
    enterprise_subject_id: record.value.target?.enterprise_subject_id,
    summary: summary.value, delivery_scope: scope.value, manifest: record.value.manifest_draft,
    ...(record.value.plan ? { expected_approval_digest: record.value.plan.approval_digest } : {}),
    ...(quoteTicket.value ? { quote_ticket_id: Number(quoteTicket.value) } : {}),
  } : {}
  try {
    const result = await api.post<Review>(base + id + '/' + action, body)
    if (activeId.value !== id || !record.value) return
    if (!result?.ok || !result.plan) throw new Error('未能核对操作回执，请重新查看原工单。')
    record.value = { ...record.value, plan: result.plan }
  } catch (cause) { error.value = cause instanceof Error ? cause.message : '操作失败，请重新核对当前状态。' }
  finally { busy.value = false }
}
</script>

<style scoped>
.solution-review { background: var(--surface, var(--admin-surface)); border: 1px solid var(--admin-border); border-radius: 12px; padding: 16px; margin-bottom: 16px; }
.solution-review h3 { margin: 0 0 12px; }
form, label { display: grid; gap: 6px; }
form { gap: 12px; max-width: 48rem; }
.lookup { display: flex; align-items: end; flex-wrap: wrap; }
input, textarea, button { font: inherit; padding: 6px 9px; }
button { justify-self: start; cursor: pointer; }
.multiline { white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
