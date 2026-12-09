<template>
  <section class="equipment-dispatch">
    <h1>逐台设备出厂交接核对</h1>
    <p>按项目装运指令逐台/套核对实物型号及批次、设备序列号、装箱清单、随机资料、出厂测试记录是否到齐。仅登记交接，不代替质量放行、测试或库存过账。</p>
    <form @submit.prevent="load">
      <label>交接单号 <input v-model.trim="code" required maxlength="64" pattern="[A-Za-z0-9_\-]+" :disabled="busy || !!pending" @input="clear" /></label>
      <button :disabled="busy || !!pending">读取原交接单</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <article v-if="detail">
      <h2>{{ detail.code }} · {{ detail.subject }}</h2>
      <p>装运指令 {{ detail.source_ref }}；收货方 {{ detail.receiver }}</p>
      <p>应交 {{ detail.expected }}；合格 {{ detail.accepted }}；差异 {{ detail.rejected }}；待确认 {{ detail.outstanding }} {{ detail.unit }}</p>
      <form v-if="['台','套'].includes(detail.unit) && detail.outstanding !== '0'" @submit.prevent="submit">
        <fieldset :disabled="busy || !!pending">
          <label>回执编号 <input v-model.trim="form.code" required maxlength="64" pattern="[A-Za-z0-9_\-]+" /></label>
          <label>原出厂点收凭证号 <input v-model.trim="form.evidence" required maxlength="200" /></label>
          <label>实际设备序列号 <input v-model.trim="form.serial" required maxlength="64" /></label>
          <label>实物型号及交付批次（按原单完整格式） <input v-model.trim="form.actual" required maxlength="200" /></label>
          <label v-for="item in checklist" :key="item.key">{{ item.label }}
            <select v-model="form[item.key]" required><option value="">请选择</option><option value="Y">齐全</option><option value="N">不齐全</option></select>
          </label>
          <label>差异说明 <input v-model.trim="form.note" maxlength="120" /></label>
          <p v-if="preview">本次合格 {{ preview.accepted }}，差异 {{ preview.rejected }} {{ detail.unit }}</p>
          <p v-else-if="validation" role="status">{{ validation }}</p>
          <button :disabled="!preview">登记并读回原凭证</button>
        </fieldset>
      </form>
      <div v-if="pending">
        <p>原回执 {{ pending.body.code }} 尚未核实。请优先读取原单；重试只会提交相同回执及原版本，不生成新编号。</p>
        <button :disabled="busy" @click="reconcile">只读核对原回执</button>
        <button :disabled="busy || !retryAllowed" @click="retry">按原凭证重试</button>
      </div>
      <h3>原始点收记录（历史普通回执不具备逐台标签）</h3>
      <ul><li v-for="entry in detail.receipts" :key="entry.code">{{ entry.code }} · {{ entry.evidence }} · 合格 {{ entry.accepted }}，差异 {{ entry.rejected }} · {{ entry.reason }} · {{ entry.recorded_at }} UTC
        <span v-if="entry.resolution">；已登记差异处置 {{ entry.resolution.evidence }}</span>
      </li></ul>
      <p>差异补交、退回或协商确认请使用原交接工作台，不重复点收原序列号。</p>
    </article>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { buildReceipt, classifyReceipt } from './equipmentDispatch.js'

const base = '/api/mod/new-energy-equipment-industry/handovers'
const checklist = [{ key: 'packing', label: '装箱清单及配套件' }, { key: 'documents', label: '随机资料' }, { key: 'report', label: '原出厂测试记录' }]
const empty = () => ({ code: '', evidence: '', serial: '', actual: '', packing: '', documents: '', report: '', note: '' })
const code = ref(''), detail = ref(null), form = ref(empty()), pending = ref(null)
const busy = ref(false), error = ref(''), notice = ref(''), retryAllowed = ref(false)
let active
const preview = computed(() => { try { return buildReceipt(detail.value, form.value) } catch { return null } })
const validation = computed(() => { try { buildReceipt(detail.value, form.value); return '' } catch (problem) { return problem.message } })
function clear() {
  detail.value = null; form.value = empty(); pending.value = null; retryAllowed.value = false
  error.value = ''; notice.value = ''
}
async function request(path, signal, body) {
  signal.throwIfAborted()
  const response = await apiFetch(base + path, { signal, ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) })
  const data = await response.json()
  signal.throwIfAborted()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败（' + response.status + '）')
  return data
}
async function read(target, signal) {
  const result = await request('/' + encodeURIComponent(target), signal)
  if (result.code !== target || !Array.isArray(result.receipts)) throw new Error('原交接单读回不匹配')
  return result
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
  if (pending.value || busy.value) return
  clear()
  const target = code.value
  return run(async signal => { detail.value = await read(target, signal) })
}
async function checkOriginal(signal, original) {
  retryAllowed.value = false
  const result = await read(original.target, signal)
  const state = classifyReceipt(result, original.body)
  detail.value = result
  if (state === 'matched') {
    pending.value = null; form.value = empty()
    notice.value = '已读回核实原设备点收凭证'
  } else if (state === 'conflict') {
    throw new Error('原编号或凭证已用于其他记录，请通过原交接单人工核对，禁止生成新编号重试')
  } else {
    retryAllowed.value = result.revision === original.body.revision
    throw new Error(retryAllowed.value ? '原回执未找到；如需重试只可提交相同原凭证' : '原单版本已变更且未找到原凭证，请人工核对，勿盲目重写')
  }
}
async function send(signal, original) {
  retryAllowed.value = false
  try { await request('/' + encodeURIComponent(original.target) + '/receipts', signal, original.body) }
  catch (problem) { if (signal.aborted) throw problem }
  await checkOriginal(signal, original)
}
function submit() {
  if (pending.value || !detail.value || detail.value.code !== code.value) return
  return run(async signal => {
    const original = { target: detail.value.code, body: buildReceipt(detail.value, { ...form.value }) }
    pending.value = original
    await send(signal, original)
  })
}
function reconcile() {
  if (pending.value) return run(signal => checkOriginal(signal, pending.value))
}
function retry() {
  if (pending.value && retryAllowed.value) return run(signal => send(signal, pending.value))
}
watch(productReadAccountEpoch, (_, __, cleanup) => {
  active = new AbortController()
  const scoped = active
  cleanup(() => scoped.abort())
  code.value = ''; clear(); busy.value = false
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.equipment-dispatch { padding: 1.25rem; min-width: 0; }
fieldset { display: flex; flex-wrap: wrap; gap: .75rem 1rem; align-items: end; border: 0; padding: 0; margin: 1rem 0; }
label { display: grid; gap: .25rem; }
input, select, button { padding: .45rem .6rem; }
li { overflow-wrap: anywhere; margin: .4rem 0; }
</style>
