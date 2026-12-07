<template>
  <section v-if="plans.length || error" class="offers" aria-label="我的企业方案">
    <h2>我的企业方案</h2>
    <p v-if="error" role="alert">{{ error }} <button type="button" @click="load">重试</button></p>
    <article v-for="plan in plans" :key="plan.landing_contact_id">
      <h3>{{ plan.work_order_no }} · {{ plan.enterprise_subject_id }}</h3>
      <p>{{ plan.summary }}</p>
      <p>交付范围 · {{ plan.delivery_scope }}</p>
      <p v-if="plan.acceptance_criteria">验收条件 · {{ plan.acceptance_criteria }}</p>
      <p v-if="plan.pricing_status === 'verified_quote' && plan.pricing_summary">原工单已确认报价 · {{ plan.pricing_summary }}。付款以原工单为准。</p>
      <p v-else>价格及付款待另行确认。</p>
      <button v-if="plan.status === 'authorized'" type="button" :disabled="busy" @click="accept(plan)">确认以上方案并领取企业开通码</button>
      <template v-else-if="plan.status === 'issued'">
        <template v-if="issued?.id === plan.landing_contact_id">
          <label>企业开通码 <output>{{ issued.code }}</output></label>
          <p>请保存此码，使用同一企业账号在桌面登录时填写。有效至 {{ expiry(plan.expires_at) }}。</p>
          <a href="/download">下载桌面端</a>
        </template>
        <button v-else type="button" :disabled="busy" @click="accept(plan, true)">换领开通码（原码立即失效）</button>
      </template>
      <p v-else>{{ statusLabels[plan.status] || '等待服务端更新' }}</p>
    </article>
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { get, post } from '../api/http'
import { useAuthStore } from '../stores/auth'

type Plan = {
  acceptance_criteria?: string; pricing_summary?: string; pricing_status?: string
  landing_contact_id: number; work_order_no: string; enterprise_subject_id: string
  summary: string; delivery_scope: string; approval_digest: string; status: string; expires_at?: string
}
const statusLabels: Record<string, string> = { awaiting_quote_review: '原报价已变更。顾问重新审批后，请重新确认并领取开通码。', approved: '等待授权领取', expired: '开通码已过期，请联系顾问重新授权。', revoked: '本次开通授权已撤销。', redeemed: '企业开通码已核销，可在桌面小C查看方案。' }
const auth = useAuthStore()
const plans = ref<Plan[]>([])
const issued = ref<{id: number; code: string} | null>(null)
const busy = ref(false)
const error = ref('')
let generation = 0

function expiry(value?: string) { return value ? new Date(value).toLocaleString('zh-CN') : '请以服务端回执为准' }

async function load() {
  const version = ++generation
  plans.value = []
  issued.value = null
  error.value = ''
  busy.value = false
  if (!auth.user?.id) return
  try {
    const result = await get<{ok: boolean; plans: Plan[]}>('/api/enterprise-solutions/offers')
    if (version === generation && result.ok) plans.value = result.plans
  } catch (cause) {
    if (version === generation) error.value = cause instanceof Error ? cause.message : '企业方案读取失败。'
  }
}
watch(() => auth.user?.id, load, { immediate: true, flush: 'sync' })

async function accept(plan: Plan, replaceCode = false) {
  if (busy.value) return
  const version = generation
  busy.value = true
  error.value = ''
  try {
    const result = await post<{ok: boolean; code: string; plan: Plan}>('/api/enterprise-solutions/' + plan.landing_contact_id + '/accept', {
      accepted: true, approval_digest: plan.approval_digest, replace_code: replaceCode,
    })
    if (version !== generation) return
    if (!result.ok || !result.code || result.plan?.landing_contact_id !== plan.landing_contact_id) throw new Error('未能核对签发回执。请刷新方案状态。')
    issued.value = { id: plan.landing_contact_id, code: result.code }
    plans.value = plans.value.map(row => row.landing_contact_id === plan.landing_contact_id ? result.plan : row)
  } catch (cause) {
    if (version === generation) error.value = cause instanceof Error ? cause.message : '未能领取，请刷新方案状态。'
  } finally { if (version === generation) busy.value = false }
}
</script>

<style scoped>
.offers { background: var(--surface, #fff); color: var(--text, #18232e); border: 1px solid #d7dee6; border-radius: 12px; padding: 16px; }
article + article { border-top: 1px solid #d7dee6; padding-top: 12px; }
p { white-space: pre-wrap; overflow-wrap: anywhere; }
output { user-select: all; font-family: monospace; overflow-wrap: anywhere; }
button { font: inherit; cursor: pointer; }
</style>
