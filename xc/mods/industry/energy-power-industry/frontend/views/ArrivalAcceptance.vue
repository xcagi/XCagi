<template>
  <section class="grading">
    <h1>设备到场分项验收</h1>
    <p>仅登记实际到场的台、套数量。每台/套按一个主要差异分类；未到场仍为待确认。原始检验表、设备序列号及安全检测记录须保存在原验收凭证。本页不办理电气安全认证、设备投运或库存过账。</p>
    <form @submit.prevent="load">
      <fieldset :disabled="busy">
        <label>交接单号 <input v-model.trim="code" required maxlength="64" pattern="[A-Za-z0-9_\-]+" @input="clear" /></label>
        <button>读取交接单</button>
      </fieldset>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <article v-if="detail">
      <h2>{{ detail.code }} · {{ detail.subject }}</h2>
      <p>项目设备清单 {{ detail.source_ref }}；项目现场 {{ detail.receiver }}</p>
      <p>应交 {{ detail.expected }}，已验收 {{ detail.accepted }}，差异 {{ detail.rejected }}，待确认 {{ detail.outstanding }} {{ detail.unit }}</p>
      <form v-if="['台', '套'].includes(detail.unit) && detail.outstanding !== '0'" @submit.prevent="submit">
        <fieldset :disabled="busy">
          <label>回执编号 <input v-model.trim="form.code" required maxlength="64" pattern="[A-Za-z0-9_\-]+" /></label>
          <label>原到场验收凭证号 <input v-model.trim="form.evidence" required maxlength="200" /></label>
          <label>实际到场量 <input v-model.trim="form.arrived" inputmode="numeric" required /></label>
          <label>到场交接合格 <input v-model.trim="form.qualified" inputmode="numeric" required /></label>
          <label>外观损伤 <input v-model.trim="form.damaged" inputmode="numeric" required /></label>
          <label>附件不齐 <input v-model.trim="form.accessories" inputmode="numeric" required /></label>
          <label>资料不齐 <input v-model.trim="form.documents" inputmode="numeric" required /></label>
          <label>差异说明 <input v-model.trim="form.note" maxlength="180" /></label>
          <p v-if="preview">合格 {{ preview.accepted }}，差异 {{ preview.rejected }} {{ detail.unit }}</p>
          <p v-else-if="form.arrived">请检查整数数量、分类平衡、待确认量和凭证信息。</p>
          <button :disabled="!preview">登记并核对回执</button>
        </fieldset>
      </form>
      <p v-else>该单不适用或已经确认完毕，请使用原交接工作区核查。</p>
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
import { buildReceipt, receiptMatches } from './arrivalAcceptance.js'

const base = '/api/mod/energy-power-industry/handovers'
const empty = () => ({ code: '', evidence: '', arrived: '', qualified: '', damaged: '0', accessories: '0', documents: '0', note: '' })
const code = ref('')
const detail = ref(null)
const form = ref(empty())
const busy = ref(false)
const error = ref('')
const notice = ref('')
let active
const preview = computed(() => {
  try { return buildReceipt(detail.value, form.value) } catch { return null }
})
function clear() {
  detail.value = null
  form.value = empty()
  error.value = ''
  notice.value = ''
}
async function request(path, signal, body) {
  signal.throwIfAborted()
  const response = await apiFetch(base + path, {
    signal, ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  const data = await response.json()
  signal.throwIfAborted()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败（' + response.status + '）')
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
  if (busy.value) return
  clear()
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
    const body = buildReceipt(row, { ...form.value })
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
      throw new Error('未确认验收结果，请保留原回执编号并读取原交接单核对后重试：' + (problem instanceof Error ? problem.message : '请求失败'))
    }
  })
}
watch(productReadAccountEpoch, (_, __, cleanup) => {
  active = new AbortController()
  const scoped = active
  cleanup(() => scoped.abort())
  code.value = ''
  clear()
  busy.value = false
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.grading { padding: 1.25rem; min-width: 0; }
fieldset { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem 1rem; border: 0; padding: 0; margin: 1rem 0; }
label { display: grid; gap: .25rem; }
input, button { padding: .45rem .6rem; }
li { overflow-wrap: anywhere; margin: .4rem 0; }
</style>
