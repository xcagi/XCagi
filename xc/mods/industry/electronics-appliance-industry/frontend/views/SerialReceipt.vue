<template>
  <section class="serial-receipt">
    <h1>装配送检序列号点收</h1>
    <p>每次依据原测试凭证登记一块板卡或一台整机的序列号及测试结果。本单序列号不可重复点收；历史通用回执没有逐件序列号，不代表完整追溯。如需最终质量放行及整改复验，请按企业已授权的 QMS 或原质量流程另行办理。</p>
    <form @submit.prevent="load">
      <label>交接单号 <input v-model.trim="code" required maxlength="64" :disabled="busy || !!pending" @input="clear" /></label>
      <button :disabled="busy">读取原交接单</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <article v-if="detail">
      <h2>{{ detail.code }} · {{ detail.subject }}</h2>
      <p>装配工单 {{ detail.source_ref }}；测试工位 {{ detail.receiver }}</p>
      <p>应交 {{ detail.expected }}，已验收 {{ detail.accepted }}，差异 {{ detail.rejected }}，待确认 {{ detail.outstanding }} {{ detail.unit }}（含历史通用回执）</p>
      <p v-if="pending">写入尚未确认，请重新读取原编号核对。</p>
      <form v-else-if="detail.outstanding !== '0'" @submit.prevent="submit">
        <fieldset :disabled="busy">
          <label>回执编号 <input v-model.trim="form.code" maxlength="64" required /></label>
          <label>原测试凭证号 <input v-model.trim="form.evidence" maxlength="200" required /></label>
          <label>序列号 <input v-model.trim="form.serial" maxlength="64" required /></label>
          <label>原测试结果 <select v-model="form.outcome" required><option value="">请选择</option><option value="P">通过</option><option value="F">未通过</option></select></label>
          <label>失败原因或备注 <input v-model.trim="form.note" maxlength="120" /></label>
          <p v-if="preview">验收 {{ preview.accepted }}，差异 {{ preview.rejected }} {{ detail.unit }}</p>
          <p v-else-if="form.serial">请检查序列号、原测试凭证、失败原因及待确认量。</p>
          <label><input v-model="confirmed" type="checkbox" required /> 已核对实物序列号、原测试结果与凭证</label>
          <button :disabled="!preview || !confirmed">登记并读回核对</button>
        </fieldset>
      </form>
      <p v-else>数量已确认；仍须核查差异和最终放行条件。</p>
      <h3>本单逐件测试记录</h3>
      <p>已登记序列号 {{ history.records.length }}；历史非序列号回执 {{ history.legacy }} 笔。</p>
      <ul><li v-for="record in history.records" :key="record.serial">{{ record.serial }} · {{ record.outcome === 'P' ? '通过' : '未通过' }} · {{ record.evidence }} · {{ record.note }}</li></ul>
      <h3>原测试点收凭证</h3>
      <ul><li v-for="entry in detail.receipts" :key="entry.code">
        {{ entry.code }} · {{ entry.evidence }} · 验收 {{ entry.accepted }}，差异 {{ entry.rejected }} · {{ entry.reason }} · {{ entry.recorded_at }} UTC
        <p v-if="entry.resolution">已登记处置：{{ entry.resolution.evidence }} · {{ entry.resolution.note }}</p>
        <p v-else-if="entry.rejected !== '0'">差异待处置，请在原装配批次送检工作区办理。</p>
      </li></ul>
    </article>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { buildReceipt, receiptMatches, validateDetail, serialHistory } from './serialReceipt.js'

const base = '/api/mod/electronics-appliance-industry/handovers'
const empty = () => ({ code: '', evidence: '', serial: '', outcome: '', note: '' })
const code = ref(''), detail = ref(null), form = ref(empty()), confirmed = ref(false)
const busy = ref(false), pending = ref(null), error = ref(''), notice = ref('')
let active
const history = computed(() => detail.value ? serialHistory(detail.value) : { records: [], legacy: 0 })
const preview = computed(() => {
  try { return buildReceipt(detail.value, form.value) } catch { return null }
})
function clear() {
  detail.value = null; form.value = empty(); confirmed.value = false
  pending.value = null; error.value = ''; notice.value = ''
}
async function request(path, signal, body) {
  signal.throwIfAborted()
  const res = await apiFetch(base + path, {
    signal, ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  })
  const data = await res.json()
  signal.throwIfAborted()
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败（' + res.status + '）')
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
  confirmed.value = false
  return run(async signal => {
    const result = validateDetail(await request('/' + encodeURIComponent(target), signal), target)
    serialHistory(result)
    detail.value = result
    const prior = pending.value
    if (!prior) { form.value = empty(); return }
    if (receiptMatches(result, prior.row, prior.body)) {
      pending.value = null; form.value = empty(); notice.value = '已读回核对原测试点收凭证'
    } else if (result.receipts.some(e => e.code === prior.body.code || e.evidence === prior.body.evidence)) {
      throw new Error('原编号或凭证存在但内容不一致，禁止重复提交，请核对原记录')
    } else {
      pending.value = null
      notice.value = '暂未查到原回执，请核对实际凭证后决定是否使用原编号重试。'
    }
  })
}
function submit() {
  const row = detail.value
  if (!row || row.code !== code.value || pending.value || !confirmed.value) return
  return run(async signal => {
    const body = buildReceipt(row, { ...form.value })
    const path = '/' + encodeURIComponent(row.code)
    pending.value = { row, body }; confirmed.value = false
    await request(path + '/receipts', signal, body)
    const result = await request(path, signal)
    if (!receiptMatches(result, row, body)) throw new Error('原测试点收凭证读回不一致')
    detail.value = result; form.value = empty(); pending.value = null
    notice.value = '已登记并读回核对原测试点收凭证'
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
.serial-receipt { padding: 1.25rem; min-width: 0; }
form, fieldset { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem 1rem; border: 0; padding: 0; margin: 1rem 0; }
label { display: grid; gap: .25rem; min-width: 0; }
input, button { padding: .45rem .6rem; max-width: 100%; }
li { overflow-wrap: anywhere; margin: .4rem 0; }
</style>
