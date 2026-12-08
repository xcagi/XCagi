<template>
  <form class="agent-clarification" @submit.prevent="submit">
    <p>{{ question.question }}</p>
    <p v-if="question.input_deadline" role="status">
      补答截止 <time :datetime="question.input_deadline.at">{{ deadlineLabel }}</time>
      <span v-if="expired"> · 已到期，请重新核对任务</span>
    </p>
    <template v-if="supported">
      <label v-for="field in question.fields" :key="questionIdentity + field.key">
        {{ field.label }}
        <template v-if="field.input_kind === 'workbook_upload'">
          <input type="file" :accept="field.accept" :disabled="busy || submitted || expired" @change="selectWorkbook($event, field)" />
          <span v-if="uploading" role="status">正在上传工作簿…</span>
        </template>
        <select v-else-if="field.options?.length" v-model="answers[field.key]" required :disabled="busy || submitted || expired">
          <option :value="undefined" disabled>请选择</option>
          <option v-for="option in field.options" :key="option" :value="option">{{ option }}</option>
        </select>
        <input v-else v-model="answers[field.key]" :type="field.type === 'number' || field.type === 'integer' ? 'number' : 'text'"
          :step="field.type === 'integer' ? 1 : 'any'" required :disabled="busy || submitted || expired" />
      </label>
      <button class="btn btn-primary btn-sm" type="submit" :disabled="busy || submitted || expired || uploading || (needsWorkbook && !uploadId)">
        {{ submitted ? '已提交，等待任务继续' : busy ? '正在提交…' : '补充信息并继续' }}
      </button>
    </template>
    <p v-else>此问题需要补充明细，请打开任务对话查看。</p>
    <p v-if="error" role="alert">{{ error }}</p>
  </form>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { agentRunsApi } from '@/api/agentRuns'
import { uploadChatArtifactsDetailed } from '@/utils/chatArtifactContext'

interface ClarificationField {
  key: string
  label: string
  type: string
  options?: string[]
  input_kind?: string
  accept?: string
  max_bytes?: number
}
export interface ClarificationQuestion {
  step_id: string
  question: string
  fields: ClarificationField[]
  input_deadline?: { at: string; wait_event: string }
  input_status?: string
}
const props = defineProps<{ runId: string; question: ClarificationQuestion }>()
const answers = reactive<Record<string, string | number>>({})
const busy = ref(false)
const submitted = ref(false)
const uploading = ref(false)
const uploadId = ref('')
const needsWorkbook = computed(() => props.question.fields.some(field => field.input_kind === 'workbook_upload'))
let uploadAttempt = 0
const error = ref('')
const localElapsed = ref(false)
const deadlineMs = computed(() => Date.parse(props.question.input_deadline?.at ?? ''))
const deadlineLabel = computed(() => Number.isFinite(deadlineMs.value)
  ? new Date(deadlineMs.value).toLocaleString() : props.question.input_deadline?.at)
const expired = computed(() => props.question.input_status === 'input_expired' || localElapsed.value)
let timer: ReturnType<typeof setTimeout> | undefined
function updateClock() {
  clearTimeout(timer)
  const remaining = deadlineMs.value - Date.now()
  localElapsed.value = Number.isFinite(remaining) && remaining <= 0
  if (Number.isFinite(remaining) && remaining > 0) timer = setTimeout(updateClock, Math.min(remaining, 2147483647))
}
watch(deadlineMs, updateClock, { immediate: true })
const supported = computed(() => props.question.fields?.length > 0 && props.question.fields.every(field => ['string', 'number', 'integer'].includes(field.type)))
const questionIdentity = computed(() => JSON.stringify([props.runId, props.question.step_id, props.question.question, props.question.fields, props.question.input_deadline]))
let revision = 0
watch(questionIdentity, () => {
  revision++
  uploadAttempt++
  uploading.value = false
  uploadId.value = ''
  busy.value = false
  Object.keys(answers).forEach(key => delete answers[key])
  submitted.value = false
  error.value = ''
})
onBeforeUnmount(() => { clearTimeout(timer); revision++; uploadAttempt++ })
async function selectWorkbook(event: Event, field: ClarificationField) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  const attempt = ++uploadAttempt
  const identity = questionIdentity.value
  const current = () => attempt === uploadAttempt && identity === questionIdentity.value
  uploading.value = false
  uploadId.value = ''
  delete answers[field.key]
  error.value = ''
  if (!file || expired.value) return
  if (input.files?.length !== 1 || !/\.xlsx$/i.test(file.name) || file.size === 0
    || !field.max_bytes || file.size > field.max_bytes) {
    input.value = ''
    error.value = '请选择一份符合大小限制的 XLSX 工作簿'
    return
  }
  uploading.value = true
  try {
    const rows = await uploadChatArtifactsDetailed([file], current, () => {})
    if (!current()) return
    if (rows.length !== 1 || !rows[0].uploadId) throw new Error()
    uploadId.value = rows[0].uploadId
    answers[field.key] = rows[0].uploadId
  } catch {
    if (current()) {
      input.value = ''
      error.value = '工作簿上传失败，请重新选择'
    }
  } finally {
    if (current()) uploading.value = false
  }
}
async function submit() {
  updateClock()
  if (expired.value || busy.value || submitted.value || uploading.value || (needsWorkbook.value && !uploadId.value) || !supported.value) return
  const parameters: Record<string, unknown> = {}
  for (const field of props.question.fields) {
    const value = answers[field.key]
    if (value === undefined || String(value).trim() === '') { error.value = `请填写${field.label}`; return }
    if (field.options?.length) {
      if (typeof value !== 'string' || !field.options.includes(value)) { error.value = `请选择${field.label}`; return }
      parameters[field.key] = value
    } else if (field.type === 'string') parameters[field.key] = String(value).trim()
    else {
      const number = Number(value)
      if (!Number.isFinite(number) || (field.type === 'integer' && !Number.isInteger(number))) { error.value = `请检查${field.label}`; return }
      parameters[field.key] = number
    }
  }
  const activeRevision = revision
  busy.value = true
  error.value = ''
  try {
    const response = await agentRunsApi.answerClarification(props.runId, {
      step_id: props.question.step_id, parameters, ...(needsWorkbook.value ? { file_upload_id: uploadId.value } : {}),
    })
    if (activeRevision !== revision) return
    if (response.success === false) throw new Error(response.message || '提交失败，请重试')
    submitted.value = true
  } catch (cause) {
    if (activeRevision === revision) error.value = cause instanceof Error ? cause.message : '提交失败，请重试'
  } finally { if (activeRevision === revision) busy.value = false }
}
</script>

<style scoped>
.agent-clarification { padding: 12px; border: 1px solid var(--border-color, #ddd); border-radius: 8px; }
label { display: flex; flex-direction: column; gap: 4px; margin-bottom: 12px; }
input, select { padding: 8px; border: 1px solid var(--border-color, #ddd); border-radius: 4px; }
[role=alert] { color: var(--danger-color, #b42318); }
</style>
