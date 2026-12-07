<template>
  <details class="cs-card">
    <summary>官网咨询接待</summary>
    <form @submit.prevent="advance">
      <label>需求单号 <input v-model.trim="number" required pattern="(XC-|xc-)?[0-9]+" placeholder="XC-000123" @input="clear" /></label>
      <p v-if="state?.requirements">{{ state.requirements }}</p>
      <fieldset v-if="state?.status === 'awaiting_review'">
        <legend>用户客服已核对需求，请填写生态伙伴评估材料</legend>
        <label>交付范围 <textarea v-model.trim="review.scope" required maxlength="1000" /></label>
        <label>验收标准 <textarea v-model.trim="review.acceptance" required maxlength="1000" /></label>
        <label>资源与依赖 <textarea v-model.trim="review.dependencies" required maxlength="1000" /></label>
      </fieldset>
      <button type="submit" :disabled="busy || state?.status === 'assessed'">{{ state?.status === 'awaiting_review' ? '提交生态伙伴评估' : '读取并推进原工单' }}</button>
      <p role="status" v-if="message">{{ message }}</p>
      <pre v-if="state?.assessment">{{ state.assessment }}</pre>
    </form>
  </details>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import api from '@/api/core'

interface Reception { status: string; work_order_id?: string; requirements?: string; assessment?: string; parent_run_id?: string; error_code?: string }
const number = ref(''), state = ref<Reception | null>(null), busy = ref(false), message = ref('')
const review = ref({ scope: '', acceptance: '', dependencies: '' })
function clear() {
  state.value = null
  message.value = ''
  review.value = { scope: '', acceptance: '', dependencies: '' }
}
async function advance() {
  const id = Number(number.value.replace(/^XC-/i, ''))
  if (!Number.isSafeInteger(id) || id < 1 || busy.value) return
  busy.value = true
  const original = number.value
  try {
    const url = `/api/xcmax/local/solution-receptions/${id}/advance`
    const result = await api.post<Reception>(url, state.value?.status === 'awaiting_review' ? review.value : null)
    if (original !== number.value) return
    state.value = result
    const labels: Record<string, string> = { assessed: '生态伙伴已评估，可进入企业方案审批。', awaiting_review: '等待填写评估材料。', queued: '小X已排队，稍后核对回执。', running: '小X正在处理。', waiting_user: '原任务等待审批或补充信息。' }
    message.value = [result.work_order_id, labels[result.status] || result.status, result.parent_run_id, result.error_code].filter(Boolean).join(' · ')
  } catch (error) {
    if (original === number.value) message.value = error instanceof Error ? error.message : '暂时无法读取交接状态。'
  } finally { busy.value = false }
}
</script>
