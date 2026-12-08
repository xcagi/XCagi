<template>
  <section class="purchase-review">
    <h1>采购订单到货核对</h1>
    <p>输入独立 ERP 采购订单行的原始数据，汇总全部精确匹配的交接与验收原凭证。物料及批次名称须与登记一致；不自动入库或结算。</p>
    <form @submit.prevent="load">
      <label>ERP 采购订单号 <input v-model.trim="form.source_ref" required maxlength="200" /></label>
      <label>采购商品及批次 <input v-model.trim="form.subject" required maxlength="200" /></label>
      <label>订单行应交量 <input v-model.trim="form.expected" required inputmode="decimal" /></label>
      <label>单位 <select v-model="form.unit"><option>件</option><option>吨</option></select></label>
      <button :disabled="busy">核对全部分批到货</button>
    </form>
    <p v-if="busy" role="status">正在读取分批交接及原凭证…</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <article v-if="result">
      <h2>{{ states[result.state] }}</h2>
      <p>匹配 {{ rows.length }} 张交接单；以下数量只统计所选单位，不将吨与件相加。</p>
      <p v-if="result.unitMismatch" role="alert">同一订单及物料存在其他单位，请人工核对。</p>
      <p v-if="result.duplicates.length" role="alert">凭证号重复，需人工确认是否重复登记：{{ result.duplicates.join('、') }}</p>
      <p>已登记 {{ result.expected }}，验收 {{ result.accepted }}，历史差异 {{ result.rejected }}，待确认 {{ result.outstanding }} {{ form.unit }}</p>
      <p>未登记 {{ result.unregistered }}，超登记 {{ result.overregistered }} {{ form.unit }}；待处置差异 {{ result.unresolved }} 笔。</p>
      <p>差异处置不改写原验收量。本页是有界多次读取，不是事务快照或 ERP 过账凭证。</p>
      <details v-for="row in rows" :key="row.code">
        <summary>{{ row.code }} · {{ row.receiver }} · 应交 {{ row.expected }} {{ row.unit }} · 待确认 {{ row.outstanding }}</summary>
        <p>读取版本 {{ row.revision }}</p>
        <ul>
          <li v-for="receipt in row.receipts" :key="receipt.code">
            {{ receipt.code }} · {{ receipt.evidence }} · 验收 {{ receipt.accepted }}，差异 {{ receipt.rejected }} {{ row.unit }} · {{ receipt.reason }} · {{ receipt.recorded_at }} UTC
            <p v-if="receipt.resolution">处置：{{ outcomes[receipt.resolution.outcome] }} · {{ receipt.resolution.evidence }} · {{ receipt.resolution.note }} · {{ receipt.resolution.recorded_at }} UTC</p>
          </li>
        </ul>
      </details>
    </article>
  </section>
</template>

<script setup>
import { ref, watch, onBeforeUnmount } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { collectPurchaseRows, reconcilePurchase } from './purchaseReview.js'

const empty = () => ({source_ref: '', subject: '', expected: '', unit: '件'})
const form = ref(empty()), rows = ref([]), result = ref(null), busy = ref(false), error = ref('')
const states = {missing: '没有匹配交接单', exception: '存在异常，需人工核对', pending: '尚有未登记、待确认或待处置事项', resolved_variance: '交接结束，历史差异已有处置记录', matched: '本次登记数量与原验收凭证核对一致'}
const outcomes = {replacement_received: '补交已签收', return_confirmed: '退回已确认', variance_agreed: '差异已协商确认'}
let active
function clear() {
  active?.abort()
  active = undefined
  rows.value = []
  result.value = null
  busy.value = false
  error.value = ''
}
watch(form, clear, {deep: true, flush: 'sync'})
watch(productReadAccountEpoch, () => { clear(); form.value = empty() }, {flush: 'sync'})
onBeforeUnmount(clear)
async function load() {
  clear()
  const input = {...form.value}, controller = new AbortController()
  active = controller
  busy.value = true
  try {
    const read = async suffix => {
      const response = await apiFetch('/api/mod/supply-chain-trade-industry/handovers' + suffix, {signal: controller.signal})
      if (!response.ok) throw new Error('交接凭证读取失败（' + response.status + '）')
      return response.json()
    }
    const entries = await collectPurchaseRows(read, input, controller.signal)
    if (active !== controller || controller.signal.aborted) return
    const reviewed = reconcilePurchase(entries, input)
    rows.value = entries
    result.value = reviewed
  } catch (problem) {
    if (active === controller && !controller.signal.aborted) error.value = problem instanceof Error ? problem.message : '核对失败'
  } finally {
    if (active === controller) busy.value = false
  }
}
</script>

<style scoped>
.purchase-review { padding: 1.25rem; min-width: 0; overflow-wrap: anywhere; }
form { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem 1rem; margin: 1rem 0; }
label { display: grid; gap: .25rem; }
button, input, select { padding: .45rem .6rem; }
details { margin: .6rem 0; }
article { border-top: 1px solid var(--xc-color-border); margin-top: 1rem; }
</style>
