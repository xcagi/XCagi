<template>
  <section class="quality-receipt">
    <h1>完工工序质量点收</h1>
    <p>按生产工单及原质检凭证登记实检、首检合格、返工候选和报废候选数量。仅核销交接量，不代替实际返工、报废审批、库存过账。</p>
    <form @submit.prevent="load">
      <label>交接单号 <input v-model.trim="code" :disabled="busy || uncertain" required maxlength="64" pattern="[A-Za-z0-9_\-]+" @input="clear" /></label>
      <button :disabled="busy">读取原交接单</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <article v-if="detail">
      <h2>{{ detail.code }} · {{ detail.subject }}</h2>
      <p>生产工单 {{ detail.source_ref }}；接收工序/成品库 {{ detail.receiver }}</p>
      <p>应交 {{ detail.expected }}，合格 {{ detail.accepted }}，差异 {{ detail.rejected }}，待确认 {{ detail.outstanding }} {{ detail.unit }}</p>
      <p v-if="uncertain">结果未确认，请保留编号并重新读取原单据。</p>
      <form v-else-if="detail.outstanding !== '0'" @submit.prevent="submit">
        <fieldset :disabled="busy">
          <label>回执编号 <input v-model.trim="form.code" required maxlength="64" pattern="[A-Za-z0-9_\-]+" /></label>
          <label>原质检凭证号 <input v-model.trim="form.evidence" required maxlength="200" /></label>
          <label v-for="(label, key) in quantities" :key="key">{{ label }} <input v-model.trim="form[key]" required inputmode="numeric" /></label>
          <label>差异原因 <input v-model.trim="form.note" maxlength="150" /></label>
          <p v-if="preview">{{ preview.reason }}</p>
          <p v-else>请核对整数数量、平衡关系及凭证。</p>
          <label><input v-model="confirmed" type="checkbox" required /> 已核对原质检凭证</label>
          <button :disabled="!preview || !confirmed">登记并读回核对</button>
        </fieldset>
      </form>
      <p v-else>数量已全部确认，仍须核查未处置差异。</p>
      <h3>历史回执</h3>
      <ul><li v-for="entry in detail.receipts" :key="entry.code">
        {{ entry.code }} · {{ entry.evidence }} · 合格 {{ entry.accepted }}，差异 {{ entry.rejected }} {{ detail.unit }} · {{ entry.reason }} · {{ entry.recorded_at }} UTC
        <p v-if="entry.resolution">已登记处置：{{ entry.resolution.evidence }} · {{ entry.resolution.note }}</p>
        <p v-else-if="entry.rejected !== '0'">差异待处置，请在原完工工序交接工作台办理。</p>
      </li></ul>
    </article>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { buildReceipt, receiptMatches, validateDetail } from './qualityReceipt.js'

const base = '/api/mod/general-manufacturing-industry/handovers'
const quantities = { inspected: '实检量', accepted: '首检合格', rework: '返工候选', scrap: '报废候选' }
const empty = () => ({ code: '', evidence: '', inspected: '', accepted: '', rework: '0', scrap: '0', note: '' })
const code = ref(''), detail = ref(null), form = ref(empty()), confirmed = ref(false)
const busy = ref(false), uncertain = ref(false), error = ref(''), notice = ref('')
let active
let pending = null
const preview = computed(() => {
  try { return buildReceipt(detail.value, form.value) } catch { return null }
})
function clear() {
  detail.value = null; form.value = empty(); confirmed.value = false
  pending = null; uncertain.value = false; error.value = ''; notice.value = ''
}
async function request(path, signal, body) {
  signal.throwIfAborted()
  const response = await apiFetch(base + path, {
    signal, ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  })
  const data = await response.json()
  signal.throwIfAborted()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败（' + response.status + '）')
  return data
}
async function run(action) {
  if (busy.value) return
  const signal = active.signal
  busy.value = true; error.value = ''; notice.value = ''
  try { await action(signal) }
  catch (problem) { if (!signal.aborted) error.value = problem instanceof Error ? problem.message : '操作失败' }
  finally { if (!signal.aborted) busy.value = false }
}
function load() {
  if (busy.value) return
  const target = code.value
  const attempted = pending
  detail.value = null; confirmed.value = false
  if (!attempted) form.value = empty()
  return run(async signal => {
    const result = validateDetail(await request('/' + encodeURIComponent(target), signal), target)
    detail.value = result
    if (attempted) {
      const existing = result.receipts.find(e => e.code === attempted.body.code || e.evidence === attempted.body.evidence)
      if (existing && !receiptMatches(result, attempted.prior, attempted.body)) {
        throw new Error('原编号或凭证已存在但内容不一致，请人工核查；未确认成功')
      }
      if (existing) {
        form.value = empty()
        notice.value = '已读回并核对原质检回执'
      } else {
        notice.value = '暂未查到原回执；请核对实际凭证及最新数量，再决定是否使用原编号重试。'
      }
    }
    pending = null; uncertain.value = false
  })
}
function submit() {
  const row = detail.value
  if (!row || row.code !== code.value || uncertain.value || !confirmed.value) return
  return run(async signal => {
    const body = buildReceipt(row, { ...form.value })
    const path = '/' + encodeURIComponent(row.code)
    pending = { prior: row, body }; uncertain.value = true; confirmed.value = false
    await request(path + '/receipts', signal, body)
    const result = await request(path, signal)
    if (!receiptMatches(result, row, body)) throw new Error('原质检凭证读回不一致，未确认成功')
    detail.value = result; form.value = empty(); pending = null; uncertain.value = false
    notice.value = '已登记并读回核对原质检回执'
  })
}
watch(productReadAccountEpoch, (_, __, cleanup) => {
  active = new AbortController()
  const scoped = active
  cleanup(() => scoped.abort())
  code.value = ''; clear(); busy.value = false
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.quality-receipt { padding: 1.25rem; min-width: 0; }
form, fieldset { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem 1rem; border: 0; padding: 0; margin: 1rem 0; }
label { display: grid; gap: .25rem; min-width: 0; }
input, button { padding: .45rem .6rem; max-width: 100%; }
li { overflow-wrap: anywhere; margin: .4rem 0; }
</style>
