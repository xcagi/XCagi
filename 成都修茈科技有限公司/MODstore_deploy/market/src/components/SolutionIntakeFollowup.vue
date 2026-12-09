<template>
  <form v-if="!sid && auth.user && !receiptId" class="intake-followup" @submit.prevent="openReceipt">
    <label for="solution-receipt-code">用官网咨询审核码查看追问</label>
    <input id="solution-receipt-code" v-model.trim="lookup" placeholder="XC-000123" maxlength="19" required pattern="[Xx][Cc]-[0-9]{6,16}" />
    <button type="submit">查看原咨询</button>
  </form>
  <section v-if="sid && hasSession" aria-labelledby="intake-followup-title" class="intake-followup">
    <h2 id="intake-followup-title">原咨询的补充资料</h2>
    <p>审核码 {{ auditCode }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="state?.status === 'waiting'" role="status">原需求已收到，目前没有待答问题。</p>
    <p v-if="state?.status === 'closed'" role="status">需求已进入正式方案复核。</p>
    <p v-if="state?.status === 'answered'" role="status">补充资料已记入原工单，供客服和生态伙伴复核。</p>
    <dl v-if="state?.status === 'answered'">
      <template v-for="(answer, field) in state.answers" :key="field">
        <dt>{{ questions[field] }}</dt><dd>{{ answer }}</dd>
      </template>
    </dl>
    <form v-if="state?.status === 'questions'" @submit.prevent="submit">
      <p>生态伙伴核对原需求后，小X请您补充以下信息。</p>
      <label v-for="field in state.fields" :key="field">
        {{ questions[field] }}
        <textarea v-model="answers[field]" required maxlength="800" rows="2" />
      </label>
      <button :disabled="busy" type="submit">提交补充资料</button>
    </form>
    <button v-if="state?.status === 'waiting' || error" :disabled="busy" type="button" @click="load">刷新追问</button>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { get, post } from '../api/http'
import { ApiError } from '../infrastructure/http/client'
import { getAccessToken } from '../infrastructure/storage/tokenStore'
import { useAuthStore } from '../stores/auth'

const questions = {
  integration: '需要对接哪些现有系统？如果无需对接，也请说明。',
  schedule: '您希望何时开始试点或上线？',
  sample: '可以用什么脱敏样例或格式说明来核对业务流程？',
}
type FieldKey = keyof typeof questions
type Followup = { status: 'waiting' | 'questions' | 'answered' | 'closed'; fields: FieldKey[]; answers?: Partial<Record<FieldKey, string>> }
const props = defineProps<{ receiptId?: number }>()
const auth = useAuthStore()
const hasSession = computed(() => Boolean(auth.user?.id || (props.receiptId && getAccessToken())))
const route = useRoute()
const router = useRouter()
const lookup = ref('')
function openReceipt() {
  const digits = /^XC-([0-9]{6,16})$/i.exec(lookup.value)?.[1]
  const id = Number(digits)
  if (Number.isSafeInteger(id) && id > 0) void router.replace({ query: { ...route.query, solution: String(id) } })
}
const sid = computed(() => {
  if (props.receiptId) return props.receiptId
  const value = route?.query.solution
  return typeof value === 'string' && /^[1-9]\d{0,15}$/.test(value) && Number.isSafeInteger(Number(value)) ? Number(value) : 0
})
const auditCode = computed(() => 'XC-' + String(sid.value).padStart(6, '0'))
const state = ref<Followup>()
const answers = ref<Partial<Record<FieldKey, string>>>({})
const busy = ref(false)
const error = ref('')
let generation = 0
const path = () => '/api/enterprise-solutions/' + sid.value + '/followup'

function showError(cause: unknown, fallback: string) {
  if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) {
    state.value = undefined
    answers.value = {}
  }
  error.value = cause instanceof Error ? cause.message : fallback
}

async function load() {
  const version = ++generation
  error.value = ''
  busy.value = false
  if (!sid.value || !hasSession.value) return
  busy.value = true
  try {
    const data = await get<Followup>(path())
    if (version === generation) state.value = data
  } catch (cause) {
    if (version === generation) showError(cause, '暂时无法读取原需求的追问。')
  } finally {
    if (version === generation) busy.value = false
  }
}
watch([sid, () => auth.user?.id, hasSession], () => {
  state.value = undefined
  answers.value = {}
  void load()
}, { immediate: true, flush: 'sync' })

let poll: ReturnType<typeof setInterval> | undefined
function checkProgress() {
  if (document.visibilityState === 'visible' && !busy.value && !error.value && state.value?.status === 'waiting') void load()
}
onMounted(() => {
  poll = setInterval(checkProgress, 30000)
  document.addEventListener('visibilitychange', checkProgress)
})
onBeforeUnmount(() => {
  ++generation
  clearInterval(poll)
  document.removeEventListener('visibilitychange', checkProgress)
})

async function submit() {
  if (busy.value || state.value?.status !== 'questions') return
  const version = generation
  busy.value = true
  error.value = ''
  try {
    const data = await post<Followup>(path(), { answers: answers.value })
    if (version === generation) {
      state.value = data
      answers.value = {}
    }
  } catch (cause) {
    if (version === generation) showError(cause, '暂时无法保存，请稍后重试。')
  } finally {
    if (version === generation) busy.value = false
  }
}
</script>

<style scoped>
.intake-followup { padding: 1rem; border: 1px solid var(--border, #d7dee6); border-radius: 12px; }
label, textarea { display: block; margin-block: .5rem; }
textarea { box-sizing: border-box; width: 100%; max-width: 46rem; font: inherit; }
button { font: inherit; cursor: pointer; }
</style>
