<template>
  <details class="enterprise-handoff" @toggle="onToggle">
    <summary>企业方案</summary>
    <p v-if="message" role="status">{{ message }}</p>
    <button v-if="failed" type="button" @click="readPlans">重新读取</button>
    <article v-for="plan in plans" :key="plan.work_order_no">
      <strong>{{ plan.work_order_no }}</strong>
      <p>{{ plan.summary }}</p>
      <p>交付范围 · {{ plan.delivery_scope }}</p>
      <p v-if="plan.acceptance_criteria">验收条件 · {{ plan.acceptance_criteria }}</p>
      <p v-if="plan.pricing_status === 'verified_quote' && plan.pricing_summary">原工单已确认报价 · {{ plan.pricing_summary }}</p>
      <p v-else>报价待确认</p>
      <button type="button" :disabled="composerBusy" @click="usePlan(plan, false)">梳理实施步骤</button>
      <button type="button" :disabled="composerBusy" @click="usePlan(plan, true)">准备交给小C执行</button>
    </article>
  </details>
</template>

<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { captureAuthSession, getAuthSessionEpoch } from '@/utils/authSessionCache'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'

type Plan = { work_order_no: string; summary: string; delivery_scope: string; pricing_status: string; acceptance_criteria?: string; pricing_summary?: string }
const props = defineProps<{ composerBusy: boolean }>()
const emit = defineEmits<{ use: [text: string] }>()
const plans = ref<Plan[]>([])
const message = ref('')
const failed = ref(false)
let generation = 0

function clear() {
  generation++
  plans.value = []
  message.value = ''
  failed.value = false
}

function onToggle(event: Event) {
  if ((event.currentTarget as HTMLDetailsElement).open) void readPlans()
  else clear()
}

async function readPlans() {
  clear()
  const request = generation
  const current = captureAuthSession()
  message.value = '正在读取已核销的方案…'
  try {
    const response = await apiFetch('/api/workspace/enterprise-solutions', { cache: 'no-store' })
    if (!response.ok) throw new Error()
    const result = await response.json()
    if (!Array.isArray(result.plans)) throw new Error()
    if (request !== generation || !current()) return
    plans.value = result.plans
    message.value = plans.value.length ? '' : '当前工作区暂无已核销的企业方案。'
  } catch {
    if (request !== generation || !current()) return
    failed.value = true
    message.value = '无法读取当前企业的方案，请检查网络和登录状态。'
  }
}

function usePlan(plan: Plan, execute: boolean) {
  if (props.composerBusy || !plans.value.includes(plan)) return
  const terms = plan.pricing_status === 'verified_quote' && plan.pricing_summary
    ? `原工单已确认报价 · ${plan.pricing_summary}。付款以原工单为准。` : '报价待确认。'
  const acceptance = plan.acceptance_criteria ? `\n验收条件 · ${plan.acceptance_criteria}` : ''
  const goal = execute ? '请在当前工作区已授权范围内执行企业方案' : '请梳理企业方案的实施步骤'
  emit('use', `${goal} ${plan.work_order_no}。\n\n${plan.summary}\n交付范围 · ${plan.delivery_scope}${acceptance}\n${terms}\n缺少资料或授权时请先询问。需要验收时请提供可独立核验的结果。`)
}
watch([getAuthSessionEpoch, productReadAccountEpoch], clear, { flush: 'sync' })
onBeforeUnmount(clear)
</script>

<style scoped>
.enterprise-handoff { padding: .45rem .75rem; border-bottom: 1px solid #dce1e8; max-height: 40%; overflow-y: auto; }
.enterprise-handoff summary { cursor: pointer; font-weight: 600; }
.enterprise-handoff p { white-space: pre-wrap; overflow-wrap: anywhere; margin: .5rem 0; }
.enterprise-handoff article { margin: .5rem 0; }
</style>
