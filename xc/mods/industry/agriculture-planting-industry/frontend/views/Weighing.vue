<template>
  <section class="weighing">
    <h1>采收过磅验收</h1>
    <p>按现有采收交接单登记净重、合格重量及拒收重量。原始毛重和皮重请保留在称重单上，本页不另建称重台账。</p>
    <form @submit.prevent="load">
      <fieldset :disabled="busy">
        <label>交接单号 <input v-model.trim="code" required maxlength="64" pattern="[A-Za-z0-9_\\-]+" @input="clearSelection" /></label>
        <button>读取交接单</button>
      </fieldset>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <article v-if="detail">
      <h2>{{ detail.code }} · {{ detail.subject }}</h2>
      <p>采收作业单 {{ detail.source_ref }}；收储点 {{ detail.receiver }}</p>
      <p>应交 {{ detail.expected }}，已验收 {{ detail.accepted }}，差异 {{ detail.rejected }}，待确认 {{ detail.outstanding }} {{ detail.unit }}</p>
      <form v-if="detail.unit === '千克' && detail.outstanding !== '0'" @submit.prevent="submit">
        <fieldset :disabled="busy">
          <label>回执编号 <input v-model.trim="form.code" required maxlength="64" pattern="[A-Za-z0-9_\\-]+" /></label>
          <label>称重验收单号 <input v-model.trim="form.evidence" required maxlength="200" /></label>
          <label>毛重（千克） <input v-model.trim="form.gross" inputmode="decimal" required /></label>
          <label>皮重（千克） <input v-model.trim="form.tare" inputmode="decimal" required /></label>
          <label>拒收重量（千克） <input v-model.trim="form.rejected" inputmode="decimal" required /></label>
          <label>差异原因 <input v-model.trim="form.reason" maxlength="300" :required="preview && preview.rejected !== '0'" /></label>
          <p v-if="preview">净重 {{ preview.net }}，合格 {{ preview.accepted }}，拒收 {{ preview.rejected }} 千克</p>
          <p v-else-if="form.gross && form.tare">请核对重量及待确认量。</p>
          <button :disabled="!preview">确认并登记验收</button>
        </fieldset>
      </form>
      <p v-else>该单不是千克交接单或已经确认完毕，请使用原交接工作区核查。</p>
      <h3>原验收凭证</h3>
      <ul><li v-for="entry in detail.receipts" :key="entry.code">
        {{ entry.code }} · {{ entry.evidence }} · 合格 {{ entry.accepted }}，差异 {{ entry.rejected }} {{ detail.unit }} · {{ entry.reason }} · {{ entry.recorded_at }} UTC
      </li></ul>
    </article>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { calculateWeighing, receiptMatches } from './weighing.js'

const base = '/api/mod/agriculture-planting-industry/handovers'
const empty = () => ({ code: '', evidence: '', gross: '', tare: '', rejected: '0', reason: '' })
const code = ref('')
const detail = ref(null)
const form = ref(empty())
const busy = ref(false)
const error = ref('')
const notice = ref('')
let active = new AbortController()
const preview = computed(() => {
  try { return calculateWeighing(detail.value, form.value.gross, form.value.tare, form.value.rejected) }
  catch { return null }
})
function clearSelection() {
  detail.value = null
  form.value = empty()
  error.value = ''
  notice.value = ''
}
async function request(suffix, signal, body) {
  signal.throwIfAborted()
  const res = await apiFetch(base + suffix, {
    signal, ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  const data = await res.json()
  signal.throwIfAborted()
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败（' + res.status + '）')
  return data
}
async function run(action) {
  if (busy.value) return
  const signal = active.signal
  busy.value = true
  error.value = ''
  notice.value = ''
  try { await action(signal) }
  catch (problem) { if (!signal.aborted) error.value = problem instanceof Error ? problem.message : '操作失败' }
  finally { if (!signal.aborted) busy.value = false }
}
function load() {
  clearSelection()
  const target = code.value
  return run(async signal => {
    const result = await request('/' + encodeURIComponent(target), signal)
    if (result.code !== target || !Array.isArray(result.receipts)) throw new Error('交接单回执不匹配')
    detail.value = result
  })
}
function submit() {
  const row = detail.value
  if (!row || row.code !== code.value) return
  return run(async signal => {
    const input = { ...form.value }
    const amounts = calculateWeighing(row, input.gross, input.tare, input.rejected)
    if (amounts.rejected !== '0' && !input.reason) throw new Error('拒收须填写差异原因')
    const body = { code: input.code, evidence: input.evidence, accepted: amounts.accepted, rejected: amounts.rejected, reason: input.reason, revision: row.revision }
    const path = '/' + encodeURIComponent(row.code)
    try {
      await request(path + '/receipts', signal, body)
      const result = await request(path, signal)
      if (result.code !== row.code || !Array.isArray(result.receipts) ||
          !result.receipts.some(entry => receiptMatches(entry, body))) throw new Error('原凭证读回不一致')
      detail.value = result
      form.value = empty()
      notice.value = '已登记并读回核对原验收凭证'
    } catch (problem) {
      if (signal.aborted) throw problem
      throw new Error('未确认验收结果，请保留原回执编号并核对后重试：' + (problem instanceof Error ? problem.message : '请求失败'))
    }
  })
}
watch(productReadAccountEpoch, (_, __, cleanup) => {
  active = new AbortController()
  const scoped = active
  cleanup(() => scoped.abort())
  code.value = ''
  clearSelection()
  busy.value = false
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.weighing { padding: 1.25rem; min-width: 0; }
fieldset { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem 1rem; border: 0; padding: 0; margin: 1rem 0; }
label { display: grid; gap: .25rem; }
input, button { padding: .45rem .6rem; }
li { overflow-wrap: anywhere; margin: .4rem 0; }
</style>
