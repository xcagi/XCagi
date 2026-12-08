<template>
  <section class="sample-receipt">
    <h1>实验室收样分项验收</h1>
    <p>按实际送达的份/瓶登记，每份或瓶只计一个主要差异。未送达仍为待确认。原封签号、采样时间、保存条件和检测报告保留于原凭证。本页不是检测或环保达标认证，不办理库存过账。</p>
    <form @submit.prevent="load">
      <fieldset :disabled="busy">
        <label>交接单号 <input v-model.trim="code" required maxlength="64" pattern="[A-Za-z0-9_\\-]+" @input="clear" /></label>
        <button>读取原交接单</button>
      </fieldset>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <article v-if="detail">
      <h2>{{ detail.code }} · {{ detail.subject }}</h2>
      <p>取样任务 {{ detail.source_ref }}；接收实验室 {{ detail.receiver }}</p>
      <p>应交 {{ detail.expected }}，正常 {{ detail.accepted }}，差异 {{ detail.rejected }}，待确认 {{ detail.outstanding }} {{ detail.unit }}</p>
      <p v-if="uncertain" role="status">结果待核对，请保留原回执编号并重新读取，未核对前不能再次提交。</p>
      <form v-else-if="detail.outstanding !== '0'" @submit.prevent="submit">
        <fieldset :disabled="busy">
          <label>回执编号 <input v-model.trim="form.code" required maxlength="64" pattern="[A-Za-z0-9_\\-]+" /></label>
          <label>原实验室收样凭证号 <input v-model.trim="form.evidence" required maxlength="200" /></label>
          <label v-for="(label, key) in quantities" :key="key">{{ label }} <input v-model.trim="form[key]" required inputmode="numeric" /></label>
          <label>差异说明 <input v-model.trim="form.note" maxlength="150" /></label>
          <p v-if="preview">正常 {{ preview.accepted }}，差异 {{ preview.rejected }} {{ detail.unit }}</p>
          <p v-else-if="form.received">请检查数量、分类平衡、待确认量及凭证信息。</p>
          <label><input v-model="confirmed" type="checkbox" required /> 已核对原收样凭证与实际差异</label>
          <button :disabled="!preview || !confirmed">登记并读回核对</button>
        </fieldset>
      </form>
      <p v-else>已全部确认数量，仍须核查未处置差异。</p>
      <h3>原收样凭证</h3>
      <ul><li v-for="entry in detail.receipts" :key="entry.code">
        {{ entry.code }} · {{ entry.evidence }} · 正常 {{ entry.accepted }}，差异 {{ entry.rejected }} {{ detail.unit }} · {{ entry.reason }} · {{ entry.recorded_at }} UTC
        <p v-if="entry.resolution">已登记处置：{{ entry.resolution.evidence }} · {{ entry.resolution.note }}</p>
        <p v-else-if="entry.rejected !== '0'">差异待处置，请在原巡检样品移交工作区办理。</p>
      </li></ul>
    </article>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { buildReceipt, receiptMatches, validateDetail } from './sampleReceipt.js'

const base = '/api/mod/environment-water-industry/handovers'
const quantities = { received: '实际收样量', accepted: '正常接收', seal: '封签破损', label: '标签不符', leak: '容器渗漏', other: '其他差异' }
const empty = () => ({ code: '', evidence: '', received: '', accepted: '', seal: '0', label: '0', leak: '0', other: '0', note: '' })
const code = ref(''), detail = ref(null), form = ref(empty()), confirmed = ref(false)
const busy = ref(false), uncertain = ref(false), error = ref(''), notice = ref('')
let active
const preview = computed(() => {
  try { return buildReceipt(detail.value, form.value) } catch { return null }
})
function clear() {
  detail.value = null; form.value = empty(); confirmed.value = false
  uncertain.value = false; error.value = ''; notice.value = ''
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
  const priorForm = uncertain.value ? { ...form.value } : null
  detail.value = null; confirmed.value = false
  if (!priorForm) form.value = empty()
  return run(async signal => {
    const result = validateDetail(await request('/' + encodeURIComponent(target), signal), target)
    detail.value = result; uncertain.value = false
    if (priorForm) {
      const existing = result.receipts.find(e => e.code === priorForm.code || e.evidence === priorForm.evidence.trim())
      if (existing) {
        form.value = empty()
        notice.value = '已查到原编号或凭证，请核对原记录，不重复提交。'
      } else {
        notice.value = '原记录暂未查到该回执，请确认实际凭证后再决定是否使用原编号重试。'
      }
    }
  })
}
function submit() {
  const row = detail.value
  if (!row || row.code !== code.value || uncertain.value || !confirmed.value) return
  return run(async signal => {
    const body = buildReceipt(row, { ...form.value })
    const path = '/' + encodeURIComponent(row.code)
    uncertain.value = true; confirmed.value = false
    try {
      await request(path + '/receipts', signal, body)
      const result = await request(path, signal)
      if (!receiptMatches(result, row, body)) throw new Error('原凭证读回不一致')
      detail.value = result; form.value = empty(); uncertain.value = false
      notice.value = '已登记并读回核对原收样凭证'
    } catch (problem) {
      if (signal.aborted) throw problem
      throw new Error('未确认收样结果，请保留原编号并重新读取核对：' + (problem instanceof Error ? problem.message : '请求失败'))
    }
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
.sample-receipt { padding: 1.25rem; min-width: 0; }
fieldset { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem 1rem; border: 0; padding: 0; margin: 1rem 0; }
label { display: grid; gap: .25rem; min-width: 0; }
input, button { padding: .45rem .6rem; max-width: 100%; }
li { overflow-wrap: anywhere; margin: .4rem 0; }
</style>
