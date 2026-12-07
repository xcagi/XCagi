<template>
  <section v-if="workflow" class="industry-handover">
    <h1>{{ workflow.title }}</h1>
    <p>{{ workflow.instructions }}</p>
    <p role="alert" v-if="error">{{ error }}</p>
    <form @submit.prevent="submitDispatch">
      <label>交接单号 <input v-model.trim="dispatch.code" required pattern="[A-Za-z0-9_\-]+" maxlength="64" /></label>
      <label>{{ workflow.subject }} <input v-model.trim="dispatch.subject" required maxlength="200" /></label>
      <label>{{ workflow.source }} <input v-model.trim="dispatch.source_ref" required maxlength="200" /></label>
      <label>{{ workflow.receiver }} <input v-model.trim="dispatch.receiver" required maxlength="200" /></label>
      <label>应交量 <input v-model="dispatch.expected" type="text" inputmode="decimal" required /></label>
      <label>单位 <select v-model="dispatch.unit" required><option v-for="unit in workflow.units" :key="unit">{{ unit }}</option></select></label>
      <button :disabled="busy">登记交接</button>
    </form>
    <h2>交接单</h2>
    <ul><li v-for="row in records" :key="row.code">
      <button :disabled="busy" @click="open(row.code)">{{ row.code }} · {{ row.subject }}</button>
      {{ statuses[row.status] }}，待确认 {{ row.outstanding }} {{ row.unit }}
    </li></ul>
    <button v-if="next" :disabled="busy" @click="run(s => listing(s, true))">加载更多</button>
    <article v-if="detail">
      <h2>{{ detail.code }} · {{ detail.subject }}</h2>
      <p>{{ workflow.source }} {{ detail.source_ref }}，{{ workflow.receiver }} {{ detail.receiver }}</p>
      <p>应交 {{ detail.expected }}，验收 {{ detail.accepted }}，差异 {{ detail.rejected }}，待确认 {{ detail.outstanding }} {{ detail.unit }}</p>
      <form v-if="Number(detail.outstanding) > 0" @submit.prevent="submitReceipt">
        <label>回执编号 <input v-model.trim="receipt.code" required maxlength="64" pattern="[A-Za-z0-9_\-]+" /></label>
        <label>{{ workflow.evidence }} <input v-model.trim="receipt.evidence" required maxlength="200" /></label>
        <label>验收量 <input v-model="receipt.accepted" inputmode="decimal" required /></label>
        <label>差异量 <input v-model="receipt.rejected" inputmode="decimal" required /></label>
        <label>差异原因 <input v-model.trim="receipt.reason" :required="Number(receipt.rejected)>0" maxlength="300" /></label>
        <button :disabled="busy">确认回执</button>
      </form>
      <ul><li v-for="entry in detail.receipts" :key="entry.code">
        {{ entry.code }} · {{ entry.evidence }} · 验收 {{ entry.accepted }}，差异 {{ entry.rejected }} {{ detail.unit }} {{ entry.reason }} · {{ entry.recorded_at }} UTC
      </li></ul>
    </article>
  </section>
  <p v-else-if="error" role="alert">{{ error }}</p>
  <p v-else-if="busy" role="status">正在读取交接单…</p>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'

type Workflow = {title: string; instructions: string; subject: string; source: string; receiver: string; evidence: string; units: string[]}
type Entry = {code: string; evidence: string; accepted: string; rejected: string; reason: string; recorded_at: string}
type Dispatch = {code: string; subject: string; source_ref: string; receiver: string; expected: string; unit: string}
type Row = Dispatch & {revision: number; accepted: string; rejected: string; outstanding: string; status: string}
type Detail = Row & {receipts: Entry[]}
const statuses: Record<string, string> = {open: '待交接', partial: '部分确认', accepted: '已全部验收', closed_with_discrepancy: '已结案，有差异'}
const props = defineProps<{ modId: string }>()
const workflow = ref<Workflow>()
const records = ref<Row[]>([])
const detail = ref<Detail>()
const next = ref('')
const busy = ref(false)
const error = ref('')
const emptyDispatch = () => ({code: '', subject: '', source_ref: '', receiver: '', expected: '', unit: ''})
const emptyReceipt = () => ({code: '', evidence: '', accepted: '', rejected: '0', reason: ''})
const dispatch = ref(emptyDispatch())
const receipt = ref(emptyReceipt())
let active = new AbortController()
async function request<T>(suffix: string, signal: AbortSignal, body?: unknown): Promise<T> {
  const res = await apiFetch('/api/mod/' + encodeURIComponent(props.modId) + '/handovers' + suffix, {
    signal, ...(body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}),
  })
  if (!res.ok) {
    const problem = await res.json().catch(() => ({}))
    throw new Error(typeof problem.detail === 'string' ? problem.detail : '请求失败（' + res.status + '）')
  }
  const data = await res.json()
  signal.throwIfAborted()
  return data
}
async function run(action: (signal: AbortSignal) => Promise<void>) {
  const signal = active.signal
  busy.value = true
  error.value = ''
  try { await action(signal) }
  catch (problem) { if (!signal.aborted) error.value = problem instanceof Error ? problem.message : '操作失败' }
  finally { if (!signal.aborted) busy.value = false }
}
async function listing(signal: AbortSignal, more = false) {
  const page = await request<{workflow: Workflow; records: Row[]; next_after: string | null}>(more ? '?after=' + encodeURIComponent(next.value) : '', signal)
  workflow.value = page.workflow
  records.value = more ? [...records.value, ...page.records] : page.records
  next.value = page.next_after || ''
  if (!dispatch.value.unit) dispatch.value.unit = page.workflow.units[0] || ''
}
async function select(code: string, signal: AbortSignal) {
  detail.value = await request<Detail>('/' + encodeURIComponent(code), signal)
}
function open(code: string) {
  receipt.value = emptyReceipt()
  return run(s => select(code, s))
}
function submitDispatch() {
  return run(async s => {
    const row = await request<Row>('', s, dispatch.value)
    dispatch.value = emptyDispatch()
    receipt.value = emptyReceipt()
    await listing(s)
    await select(row.code, s)
  })
}
function submitReceipt() {
  const row = detail.value
  if (!row) return
  return run(async s => {
    await request('/' + encodeURIComponent(row.code) + '/receipts', s, {...receipt.value, revision: row.revision})
    receipt.value = emptyReceipt()
    await select(row.code, s)
    await listing(s)
  })
}
watch([() => props.modId, productReadAccountEpoch], (_, __, cleanup) => {
  active = new AbortController()
  const scoped = active
  cleanup(() => scoped.abort())
  workflow.value = undefined
  detail.value = undefined
  records.value = []
  next.value = ''
  dispatch.value = emptyDispatch()
  receipt.value = emptyReceipt()
  void run(s => listing(s))
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.industry-handover { padding: 1.25rem; min-width: 0; }
form { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem 1rem; margin: 1rem 0; }
label { display: grid; gap: .25rem; }
button, input, select { padding: .45rem .6rem; }
li { margin: .4rem 0; overflow-wrap: anywhere; }
article { border-top: 1px solid var(--xc-color-border); margin-top: 1rem; }
</style>
