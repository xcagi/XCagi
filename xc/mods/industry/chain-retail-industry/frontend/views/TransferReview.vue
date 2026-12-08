<template>
  <section class="transfer-review">
    <h1>门店调拨核对</h1>
    <p>按调入门店核对原 ERP 调拨单的点收与差异。仅核对已登记交接，不代表 ERP 库存已过账。</p>
    <router-link to="/mod/chain-retail-industry/handover">打开原交接工作区办理点收或差异处置</router-link>
    <p role="alert" v-if="error">{{ error }}</p>
    <div class="filters">
      <label>调入门店 <input v-model.trim="receiver" maxlength="200" placeholder="完整门店名称" /></label>
      <label>待办类型 <select v-model="mode">
        <option value="actionable">全部待办</option><option value="pending">待点收</option>
        <option value="disputed">差异待处置</option><option value="all">全部交接</option>
      </select></label>
      <button type="button" :disabled="busy" @click="refresh">重新读取</button>
      <button v-if="next" type="button" :disabled="busy" @click="loadMore">读取下一页</button>
    </div>
    <p role="status" v-if="busy">读取原交接回执中…</p>
    <p v-if="loaded">已读取 {{ rows.length }} 单，当前筛选 {{ filtered.length }} 单。
      {{ next ? '仍有未读取的交接单，不能视为全部门店核对完成。' : '已到本次分页末尾；数据可能随业务办理变化，请刷新复核。' }}
    </p>
    <p v-if="loaded && !filtered.length">当前已读取范围内无匹配交接单。</p>
    <div class="table-wrap" v-if="filtered.length">
      <table>
        <thead><tr><th>交接单</th><th>ERP 调拨单</th><th>调入门店</th><th>商品</th><th>应交</th><th>验收</th><th>待点收</th><th>差异待处置</th></tr></thead>
        <tbody><tr v-for="row in filtered" :key="row.code">
          <td><button type="button" :disabled="busy" @click="open(row.code)">{{ row.code }}</button></td>
          <td>{{ row.source_ref }}</td><td>{{ row.receiver }}</td><td>{{ row.subject }}</td>
          <td>{{ row.expected }} {{ row.unit }}</td><td>{{ row.accepted }} {{ row.unit }}</td>
          <td>{{ row.outstanding }} {{ row.unit }}</td><td>{{ row.unresolved_receipts }} 笔</td>
        </tr></tbody>
      </table>
    </div>
    <article v-if="detail">
      <h2>{{ detail.code }} · {{ detail.receiver }} · 原点收凭证</h2>
      <p>ERP 调拨单 {{ detail.source_ref }}，{{ detail.subject }}；待点收 {{ detail.outstanding }} {{ detail.unit }}，差异待处置 {{ detail.unresolved_receipts }} 笔。</p>
      <p v-if="!detail.receipts.length">尚无点收凭证。</p>
      <ul><li v-for="receipt in detail.receipts" :key="receipt.code">
        {{ receipt.code }} · {{ receipt.evidence }} · 验收 {{ receipt.accepted }}，差异 {{ receipt.rejected }} {{ detail.unit }} · {{ receipt.recorded_at }} UTC
        <span v-if="receipt.reason"> · {{ receipt.reason }}</span>
        <p v-if="receipt.resolution">处置凭证：{{ receipt.resolution.evidence }} · {{ receipt.resolution.note }} · {{ receipt.resolution.recorded_at }} UTC</p>
        <p v-else-if="Number(receipt.rejected) > 0">差异待处置</p>
      </li></ul>
    </article>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { filterTransfers, mergeTransferPage } from './transferReview.js'

const endpoint = '/api/mod/chain-retail-industry/handovers'
const rows = ref([])
const next = ref(null)
const receiver = ref('')
const mode = ref('actionable')
const detail = ref(null)
const loaded = ref(false)
const busy = ref(false)
const error = ref('')
const filtered = computed(() => filterTransfers(rows.value, receiver.value, mode.value))
let active
async function request(suffix, signal) {
  const response = await apiFetch(endpoint + suffix, { signal })
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}))
    throw new Error(typeof problem.detail === 'string' ? problem.detail : '请求失败（' + response.status + '）')
  }
  const data = await response.json()
  signal.throwIfAborted()
  return data
}
async function run(action) {
  if (busy.value) return
  const signal = active.signal
  busy.value = true
  error.value = ''
  try { await action(signal) }
  catch (problem) { if (!signal.aborted) error.value = problem instanceof Error ? problem.message : '读取失败' }
  finally { if (!signal.aborted) busy.value = false }
}
async function readPage(after, signal) {
  const page = await request(after ? '?after=' + encodeURIComponent(after) : '', signal)
  const result = mergeTransferPage(after ? rows.value : [], after, page)
  rows.value = result.rows
  next.value = result.next
  loaded.value = true
}
function refresh() {
  if (busy.value) return
  rows.value = []
  next.value = null
  detail.value = null
  loaded.value = false
  return run(signal => readPage('', signal))
}
function loadMore() {
  const cursor = next.value
  if (cursor) return run(signal => readPage(cursor, signal))
}
function open(code) {
  if (busy.value) return
  detail.value = null
  return run(async signal => {
    const data = await request('/' + encodeURIComponent(code), signal)
    if (data?.code !== code || !Array.isArray(data.receipts)) throw new Error('原点收凭证回执无效')
    detail.value = data
  })
}
watch(productReadAccountEpoch, (_, __, cleanup) => {
  active = new AbortController()
  const scoped = active
  cleanup(() => scoped.abort())
  receiver.value = ''
  mode.value = 'actionable'
  busy.value = false
  void refresh()
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.transfer-review { padding: 1.25rem; min-width: 0; }
.filters { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem; margin: 1rem 0; }
label { display: grid; gap: .25rem; }
button, input, select { padding: .45rem .6rem; }
.table-wrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: .5rem; border-bottom: 1px solid var(--xc-color-border); overflow-wrap: anywhere; }
article { margin-top: 1rem; }
</style>
