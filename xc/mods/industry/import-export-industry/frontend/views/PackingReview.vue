<template>
  <section class="packing-review">
    <h1>装箱单核对</h1>
    <p>对照外部装箱单与本企业原货代交接及签收记录。只读核对，不代表报关放行、库存过账或结算。</p>
    <form @submit.prevent="load">
      <label>交接单号 <input v-model.trim="form.code" required maxlength="64" pattern="[A-Za-z0-9_\-]+" /></label>
      <label>外部装箱单编号 <input v-model.trim="form.source_ref" required maxlength="200" /></label>
      <label>承运代理 <input v-model.trim="form.receiver" required maxlength="200" /></label>
      <label>装箱数量 <input v-model.trim="form.expected" required inputmode="decimal" /></label>
      <label>单位 <select v-model="form.unit"><option>箱</option><option>托</option></select></label>
      <button :disabled="busy">读取并核对</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="busy" role="status">正在读取原凭证…</p>
    <article v-if="result && detail">
      <h2>{{ states[result.state] }}</h2>
      <p v-if="result.mismatches.length">不一致：{{ result.mismatches.join('、') }}</p>
      <p>原交接单 {{ detail.code }} · 装箱单 {{ detail.source_ref }} · 承运代理 {{ detail.receiver }}</p>
      <p>应交 {{ detail.expected }}，验收 {{ detail.accepted }}，差异 {{ detail.rejected }}，待确认 {{ result.outstanding }} {{ detail.unit }}</p>
      <p>差异待处置 {{ result.unresolved }} 笔；本次读取版本 {{ detail.revision }}。</p>
      <p>历史差异数量不因处置而消失；本页仅为一次读取，不是放行凭证。</p>
      <h3>原签收及处置凭证</h3>
      <p v-if="!detail.receipts.length">尚无签收回执。</p>
      <ul>
        <li v-for="entry in detail.receipts" :key="entry.code">
          {{ entry.code }} · {{ entry.evidence }} · 验收 {{ entry.accepted }}，差异 {{ entry.rejected }} {{ detail.unit }} · {{ entry.reason }} · {{ entry.recorded_at }} UTC
          <p v-if="entry.resolution">处置：{{ outcomes[entry.resolution.outcome] }} · {{ entry.resolution.evidence }} · {{ entry.resolution.note }} · {{ entry.resolution.recorded_at }} UTC</p>
        </li>
      </ul>
    </article>
  </section>
</template>

<script setup>
import { ref, watch, onBeforeUnmount } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { reviewPacking } from './packingReview.js'

const empty = () => ({code: '', source_ref: '', receiver: '', expected: '', unit: '箱'})
const form = ref(empty())
const detail = ref(null), result = ref(null), error = ref(''), busy = ref(false)
const states = {mismatch: '外部单据不一致', pending: '仍有待确认或待处置事项', resolved_variance: '交接已结束，历史差异已有处置记录', matched: '装箱交接数量与凭证核对一致'}
const outcomes = {replacement_received: '补交已签收', return_confirmed: '退回已确认', variance_agreed: '差异已协商确认'}
let active
function clear() {
  active?.abort()
  active = undefined
  detail.value = null
  result.value = null
  error.value = ''
  busy.value = false
}
watch(form, clear, {deep: true, flush: 'sync'})
watch(productReadAccountEpoch, () => { clear(); form.value = empty() }, {flush: 'sync'})
onBeforeUnmount(clear)
async function load() {
  clear()
  const input = {...form.value}
  if (!/^[A-Za-z0-9_-]{1,64}$/.test(input.code)) { error.value = '请输入有效交接单号'; return }
  const controller = new AbortController()
  active = controller
  busy.value = true
  try {
    const response = await apiFetch('/api/mod/import-export-industry/handovers/' + encodeURIComponent(input.code), {signal: controller.signal})
    if (!response.ok) throw new Error('原交接凭证读取失败（' + response.status + '）')
    const row = await response.json()
    if (active !== controller || controller.signal.aborted) return
    const reviewed = reviewPacking(row, input)
    detail.value = row
    result.value = reviewed
  } catch (problem) {
    if (active === controller && !controller.signal.aborted) error.value = problem instanceof Error ? problem.message : '核对失败'
  } finally {
    if (active === controller) busy.value = false
  }
}
</script>

<style scoped>
.packing-review { padding: 1.25rem; min-width: 0; }
form { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem 1rem; margin: 1rem 0; }
label { display: grid; gap: .25rem; }
button, input, select { padding: .45rem .6rem; }
article { border-top: 1px solid var(--xc-color-border); margin-top: 1rem; overflow-wrap: anywhere; }
</style>
