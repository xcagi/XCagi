<template>
  <section class="waybill-review">
    <h1>托运单分站签收核对</h1>
    <p>按收货站点、货物及单位分别核对原交接单与签收回单，不替代运输调度或 ERP 过账。</p>
    <form @submit.prevent="load">
      <label>托运单号 <input v-model.trim="source" required maxlength="200" /></label>
      <button :disabled="busy">核对签收回单</button>
    </form>
    <p v-if="busy" role="status">正在读取原凭证…</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <article v-if="result">
      <h2>{{ states[result.state] }}</h2>
      <p>匹配 {{ rows.length }} 张原交接单；待处置差异 {{ result.unresolved }} 笔。</p>
      <p v-if="result.duplicates.length" role="alert">回单或处置凭证编号重复，暂停数量汇总：{{ result.duplicates.join('、') }}</p>
      <table v-if="result.groups.length">
        <thead><tr><th>站点</th><th>货物</th><th>单位</th><th>应交</th><th>验收</th><th>历史差异</th><th>待确认</th><th>待处置笔数</th></tr></thead>
        <tbody><tr v-for="g in result.groups" :key="JSON.stringify([g.receiver,g.subject,g.unit])">
          <td>{{ g.receiver }}</td><td>{{ g.subject }}</td><td>{{ g.unit }}</td><td>{{ g.expected }}</td><td>{{ g.accepted }}</td><td>{{ g.rejected }}</td><td>{{ g.outstanding }}</td><td>{{ g.pending }}</td>
        </tr></tbody>
      </table>
      <p>仅核对系统已登记记录；无外部运单总量或实时事务快照，不能证明实际运输已完成。差异处置不改写原回单数量。</p>
      <details v-for="row in rows" :key="row.code">
        <summary>{{ row.code }} · {{ row.receiver }} · {{ row.subject }} · {{ row.expected }} {{ row.unit }}</summary>
        <p>版本 {{ row.revision }} · 待确认 {{ row.outstanding }} {{ row.unit }}</p>
        <ul><li v-for="r in row.receipts" :key="r.code">
          {{ r.code }} · {{ r.evidence }} · 验收 {{ r.accepted }} · 差异 {{ r.rejected }} {{ row.unit }} · {{ r.reason }} · {{ r.recorded_at }} UTC
          <p v-if="r.resolution">处置：{{ outcomes[r.resolution.outcome] }} · {{ r.resolution.evidence }} · {{ r.resolution.note }} · {{ r.resolution.recorded_at }} UTC</p>
        </li></ul>
      </details>
    </article>
  </section>
</template>
<script setup>
import { ref, watch, onBeforeUnmount } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { collectWaybill, reconcileWaybill } from './waybillReview.js'
const source = ref(''), rows = ref([]), result = ref(null), busy = ref(false), error = ref('')
const states = {missing:'未找到登记记录',exception:'凭证异常，暂停汇总',pending:'存在待确认或待处置事项',resolved_variance:'已登记的差异均有处置记录',matched:'已登记的交接与回单一致'}
const outcomes = {replacement_received:'补交已签收',return_confirmed:'退回已确认',variance_agreed:'差异已协商确认'}
let active
function clear() {
  active?.abort()
  active = undefined
  rows.value = []
  result.value = null
  busy.value = false
  error.value = ''
}
watch(source, clear, {flush:'sync'})
watch(productReadAccountEpoch, () => { clear(); source.value = '' }, {flush:'sync'})
onBeforeUnmount(clear)
async function load() {
  clear()
  const input = source.value, controller = new AbortController()
  active = controller
  busy.value = true
  try {
    const read = async suffix => {
      const response = await apiFetch('/api/mod/logistics-transport-industry/handovers' + suffix, {signal:controller.signal})
      if (!response.ok) throw Error('原凭证读取失败（' + response.status + '）')
      return response.json()
    }
    const entries = await collectWaybill(read, input, controller.signal)
    if (active !== controller || controller.signal.aborted) return
    const reviewed = reconcileWaybill(entries, input)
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
.waybill-review { padding: 1.25rem; min-width: 0; overflow-wrap: anywhere; overflow-x: auto; }
form { display: flex; gap: 1rem; flex-wrap: wrap; align-items: end; margin: 1rem 0; }
label { display: grid; gap: .25rem; }
button, input { padding: .45rem .6rem; }
table { border-collapse: collapse; }
th, td { padding: .5rem; border: 1px solid var(--xc-color-border); }
details { margin: .6rem 0; }
</style>
