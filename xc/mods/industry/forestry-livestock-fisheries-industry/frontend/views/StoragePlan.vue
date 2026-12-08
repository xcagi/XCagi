<template>
  <section class="storage-plan">
    <h1>收储计划结案核对</h1>
    <p>按原收储计划号集中核对已登记批次。未交接数量和未处置差异分别核对，千克与箱不混加。本页不是ERP权威计划或库存快照，不办理库存过账，也不自动结案。</p>
    <form @submit.prevent="load">
      <fieldset :disabled="busy">
        <label>收储计划号 <input v-model.trim="source" maxlength="200" required @input="clear" /></label>
        <button>核对计划</button>
      </fieldset>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <article v-if="plan">
      <h2>{{ source }} · {{ plan.rows.length }} 笔已登记收储单</h2>
      <p v-if="stale" role="status">数据已变化或写入结果未确认，请重新核对计划后继续操作。</p>
      <p v-else-if="!plan.rows.length">未查到该计划的已登记收储单，不代表外部收储计划不存在。</p>
      <p v-else>分页读取并非事务级快照；未发现待办也须与原计划及凭证核对。</p>
      <ul v-if="!stale"><li v-for="total in plan.totals" :key="total.unit">
        {{ total.unit }}：{{ total.batches }}批，应交 {{ total.expected }}，合格 {{ total.accepted }}，
        差异 {{ total.rejected }}，待确认 {{ total.outstanding }}；{{ total.pendingBatches }}批待确认，
        {{ total.unresolved }}笔差异待处置。
      </li></ul>
      <fieldset :disabled="busy || stale">
        <label>选择收储批次
          <select v-model="selected" @change="openDetail">
            <option value="">请选择</option>
            <option v-for="row in plan.rows" :key="row.code" :value="row.code">
              {{ row.code }} · {{ row.subject }} · {{ row.receiver }} · 待确认 {{ row.outstanding }} {{ row.unit }} · 差异待办 {{ row.unresolved_receipts }}
            </option>
          </select>
        </label>
      </fieldset>
      <article v-if="detail">
        <h3>{{ detail.code }} · {{ detail.subject }}</h3>
        <p>收储点 {{ detail.receiver }}，待确认 {{ detail.outstanding }} {{ detail.unit }}</p>
        <ul><li v-for="receipt in detail.receipts" :key="receipt.code">
          {{ receipt.code }} · 原过磅凭证 {{ receipt.evidence }} · 合格 {{ receipt.accepted }}，
          差异 {{ receipt.rejected }} {{ detail.unit }} · {{ receipt.reason }} · {{ receipt.recorded_at }} UTC
          <p v-if="receipt.resolution">已登记处置：{{ labels[receipt.resolution.outcome] }} · {{ receipt.resolution.evidence }} · {{ receipt.resolution.note }} · {{ receipt.resolution.recorded_at }} UTC</p>
          <button v-else-if="receipt.rejected !== '0'" :disabled="busy || stale" @click="choose(receipt)">登记实际处置</button>
        </li></ul>
        <form v-if="target" @submit.prevent="submit">
          <fieldset :disabled="busy || stale">
            <legend>处置原回执 {{ target.code }}</legend>
            <label>实际处置结果 <select v-model="form.outcome" required>
              <option value="">请选择</option>
              <option v-for="(label, value) in labels" :key="value" :value="value">{{ label }}</option>
            </select></label>
            <label>独立处置凭证号 <input v-model.trim="form.evidence" required maxlength="200" /></label>
            <label>处置说明 <input v-model.trim="form.note" required maxlength="200" /></label>
            <label><input v-model="confirmed" type="checkbox" required /> 已核对原凭证及实际处置结果</label>
            <button :disabled="!confirmed">登记并读回核对</button>
          </fieldset>
        </form>
      </article>
    </article>
  </section>
</template>

<script setup>
import { ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { collectPlan, resolutionBody, resolutionMatches, summarizePlan } from './storagePlan.js'

const base = '/api/mod/forestry-livestock-fisheries-industry/handovers'
const labels = { replacement_received: '实际补交已签收', return_confirmed: '实际退回已确认', variance_agreed: '双方已确认差异' }
const empty = () => ({ outcome: '', evidence: '', note: '' })
const source = ref(''), plan = ref(null), selected = ref(''), detail = ref(null), target = ref(null)
const form = ref(empty()), confirmed = ref(false), stale = ref(false), busy = ref(false), error = ref(''), notice = ref('')
let active
function resetTarget() { target.value = null; form.value = empty(); confirmed.value = false }
function clear() {
  plan.value = null; selected.value = ''; detail.value = null; resetTarget()
  stale.value = false; error.value = ''; notice.value = ''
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
  clear()
  const key = source.value
  return run(async signal => {
    const result = await collectPlan(key, after => request('?' + new URLSearchParams({ source_ref: key, after }), signal))
    signal.throwIfAborted()
    plan.value = result
  })
}
function openDetail() {
  if (busy.value || stale.value) return
  detail.value = null; resetTarget()
  const row = plan.value?.rows.find(r => r.code === selected.value)
  if (!row) return
  return run(async signal => {
    const result = await request('/' + encodeURIComponent(row.code), signal)
    signal.throwIfAborted()
    if (result.code !== row.code || !Array.isArray(result.receipts)) throw new Error('收储批次回执不匹配')
    summarizePlan([result], source.value)
    detail.value = result
    if (['revision', 'unresolved_receipts', 'expected', 'accepted', 'rejected', 'outstanding', 'unit'].some(k => result[k] !== row[k])) stale.value = true
  })
}
function choose(receipt) {
  if (busy.value || stale.value || !detail.value?.receipts.includes(receipt)) return
  resetTarget(); target.value = receipt
}
function submit() {
  if (busy.value || stale.value || !confirmed.value || !target.value || !detail.value) return
  const row = detail.value, receipt = target.value
  return run(async signal => {
    const body = resolutionBody(receipt, form.value)
    const path = '/' + encodeURIComponent(row.code)
    stale.value = true
    try {
      await request(path + '/receipts/' + encodeURIComponent(receipt.code) + '/resolution', signal, body)
      const result = await request(path, signal)
      signal.throwIfAborted()
      if (!resolutionMatches(result, row, receipt, body)) throw new Error('处置凭证读回不一致')
      detail.value = result; resetTarget()
      notice.value = '已登记并读回核对处置凭证；请重新核对整个计划。'
    } catch (problem) {
      if (signal.aborted) throw problem
      throw new Error('未确认处置结果，请保留原凭证号并重新读取后核对，不要重复办理：' + (problem instanceof Error ? problem.message : '请求失败'))
    }
  })
}
watch(productReadAccountEpoch, (_, __, cleanup) => {
  active = new AbortController()
  const scoped = active
  cleanup(() => scoped.abort())
  source.value = ''; clear(); busy.value = false
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.storage-plan { padding: 1.25rem; min-width: 0; }
fieldset { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem 1rem; border: 0; padding: 0; margin: 1rem 0; }
label { display: grid; gap: .25rem; min-width: 0; }
input, select, button { padding: .45rem .6rem; max-width: 100%; }
li { overflow-wrap: anywhere; margin: .4rem 0; }
</style>
