<template>
  <details class="cs-card">
    <summary>官网咨询接待</summary>
    <SolutionReceptionQueue @select="selectConsultation" />
    <form @submit.prevent="advance(readyToReview)">
      <label>需求单号 <input v-model.trim="number" required pattern="(XC-|xc-)?[0-9]+" placeholder="XC-000123" @input="clear" /></label>
      <p v-if="state?.requirements">{{ state.requirements }}</p>
      <dl v-if="state?.confirmed_questionnaire && Object.keys(state.confirmed_questionnaire).length" aria-label="客户确认的业务问卷">
        <template v-for="(value, label) in state.confirmed_questionnaire" :key="label">
          <dt>{{ label }}</dt><dd style="white-space: pre-line">{{ value }}</dd>
        </template>
      </dl>
      <dl v-if="state?.customer_answers && Object.keys(state.customer_answers).length" aria-label="客户在原单补充的资料">
        <template v-for="(value, key) in state.customer_answers" :key="key">
          <dt>{{ fieldLabels[key] }}</dt><dd>{{ value }}</dd>
        </template>
      </dl>
      <p v-if="state?.intake_review">生态伙伴前期核对 · {{ statusText(state.intake_review.status) }}</p>
      <fieldset v-if="readyToReview">
        <legend>用户客服已核对需求，请填写生态伙伴评估材料</legend>
        <label>交付范围 <textarea v-model.trim="review.scope" required maxlength="1000" /></label>
        <label>验收标准 <textarea v-model.trim="review.acceptance" required maxlength="1000" /></label>
        <label>资源与依赖 <textarea v-model.trim="review.dependencies" required maxlength="1000" /></label>
      </fieldset>
      <button v-if="readyToReview" type="button" :disabled="busy" @click="advance(false)">读取客户最新补充</button>
      <button type="submit" :disabled="busy || state?.status === 'assessed'">{{ readyToReview ? '提交生态伙伴评估' : '读取并推进原工单' }}</button>
      <p role="status" v-if="message">{{ message }}</p>
      <section v-for="item in approvals" :key="item.approval_run_id">
        <p>{{ state?.work_order_id }} · {{ item.task_summary }} · 子任务 {{ item.approval_run_id }}</p>
        <button type="button" :disabled="busy" @click="approve(item)">批准并执行此员工任务</button>
      </section>
      <RouterLink v-if="state?.status === 'assessed'" :to="{ name: 'delivery-center', query: { solution: 'XC-' + number.replace(/^XC-/i, '').padStart(6, '0') } }">审批此方案</RouterLink>
      <pre v-if="state?.assessment">{{ state.assessment }}</pre>
    </form>
  </details>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import api from '@/api/core'
import { approveRunWithFreshGrant } from '@host/api/agentRunApproval'
import SolutionReceptionQueue from './SolutionReceptionQueue.vue'

interface Reception { status: string; work_order_id?: string; requirements?: string; assessment?: string; parent_run_id?: string; error_code?: string; approval_run_id?: string; approval_step_id?: string; task_summary?: string; intake_review?: Reception | null; customer_answers?: Record<string, string>; confirmed_questionnaire?: Record<string, string> }
const number = ref(''), state = ref<Reception | null>(null), busy = ref(false), message = ref('')
const review = ref({ scope: '', acceptance: '', dependencies: '' })
const readyToReview = computed(() => state.value?.status === 'awaiting_review'
  && (state.value.intake_review === undefined || state.value.intake_review?.status === 'employee_read'))
const approvals = computed(() => [state.value, state.value?.intake_review].filter(
  (item): item is Reception => !!item && item.status === 'awaiting_employee_approval' && !!item.approval_run_id,
))
const fieldLabels: Record<string, string> = { integration: '需对接的系统', schedule: '试点或上线时间', sample: '业务样例说明' }
const statusLabels: Record<string, string> = { awaiting_employee_approval: '等待值班人员核对并批准原员工任务。', assessed: '生态伙伴已评估，可进入企业方案审批。', awaiting_review: '等待填写评估材料。', queued: '小X已排队，稍后核对回执。', running: '小X正在处理。', waiting_user: '原任务等待审批或补充信息。', employee_read: '已读取原任务回执。' }
const statusText = (status: string) => statusLabels[status] || status
function clear() {
  state.value = null
  message.value = ''
  review.value = { scope: '', acceptance: '', dependencies: '' }
}
function selectConsultation(value: string) {
  number.value = value
  clear()
}
async function approve(item: Reception) {
  const original = number.value, runId = item.approval_run_id, stepId = item.approval_step_id
  if (busy.value || !runId || !stepId) return
  busy.value = true
  try {
    const receipt = await approveRunWithFreshGrant(runId, {
      expectedStepId: stepId,
      isCurrent: () => number.value === original && approvals.value.some(candidate => candidate.approval_run_id === runId),
    })
    if (number.value !== original) return
    message.value = receipt?.success ? '已提交原任务审批，请读取执行回执。' : '原任务状态已变化，请重新读取。'
    item.status = 'pending_readback'
  } catch (error) {
    if (number.value === original) message.value = error instanceof Error ? error.message : '原任务审批失败。'
  } finally { busy.value = false }
}
async function advance(submitReview: boolean) {
  const id = Number(number.value.replace(/^XC-/i, ''))
  if (!Number.isSafeInteger(id) || id < 1 || busy.value) return
  busy.value = true
  const original = number.value
  try {
    const url = `/api/xcmax/local/solution-receptions/${id}/advance?parallel_intake=true`
    const result = await api.post<Reception>(url, submitReview && readyToReview.value ? review.value : null)
    if (original !== number.value) return
    state.value = result
    message.value = [result.work_order_id, statusText(result.status), result.parent_run_id, result.error_code].filter(Boolean).join(' · ')
  } catch (error) {
    if (original === number.value) message.value = error instanceof Error ? error.message : '暂时无法读取交接状态。'
  } finally { busy.value = false }
}
</script>
