<template>
  <section class="wave-review">
    <h1>波次待交接复核</h1>
    <p>按配送班组、拣货波次及货物和单位核对已登记交接。分页结果不是原子快照，也不代表 ERP 库存、出库指令总量或实际派工。</p>
    <button :disabled="busy" @click="refresh">重新核对</button>
    <RouterLink to="/mod/warehousing-distribution-industry/handover">返回波次出库交接办理</RouterLink>
    <p v-if="busy" role="status">正在读取交接清单…</p>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <template v-else-if="review">
      <p>本次核对完成：{{ review.rows.length }} 笔待点收或待处置交接单。</p>
      <label>配送班组 <input v-model.trim="receiver" placeholder="精确班组名称（留空显示全部）" /></label>
      <p v-if="!groups.length">本次读取范围内无匹配待办。</p>
      <h2>班组待办汇总</h2>
      <ul><li v-for="group in groups" :key="group.key">
        {{ group.receiver }} · {{ group.subject }} · 待点收 {{ group.outstanding }} {{ group.unit }}；
        {{ group.pending }} 单待点收，{{ group.discrepancies }} 笔差异待处置
      </li></ul>
      <h2>原交接单索引</h2>
      <ul><li v-for="row in rows" :key="row.code">
        {{ row.code }} · ERP 出库指令号 {{ row.source_ref }} · {{ row.receiver }} · {{ row.subject }}；
        待点收 {{ row.outstanding }} {{ row.unit }}，{{ row.unresolved_receipts }} 笔差异待处置
      </li></ul>
    </template>
  </section>
</template>

<script setup>
import { computed, ref, shallowRef, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { loadWaveReview } from './waveReview.js'

const review = shallowRef(null)
const receiver = ref('')
const busy = ref(false)
const error = ref('')
const groups = computed(() => (review.value?.groups || []).filter(row => !receiver.value || row.receiver === receiver.value))
const rows = computed(() => (review.value?.rows || []).filter(row => !receiver.value || row.receiver === receiver.value))
let active
async function readPage(after, signal) {
  const response = await apiFetch('/api/mod/warehousing-distribution-industry/handovers' +
    (after ? '?after=' + encodeURIComponent(after) : ''), { signal })
  if (!response.ok) throw new Error('交接核对失败（' + response.status + '）')
  return response.json()
}
async function refresh() {
  active?.abort()
  const current = new AbortController()
  active = current
  const { signal } = current
  review.value = null
  error.value = ''
  busy.value = true
  try {
    const result = await loadWaveReview(readPage, signal)
    signal.throwIfAborted()
    review.value = result
  } catch (problem) {
    if (!signal.aborted) error.value = problem instanceof Error ? problem.message : '交接核对失败'
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
watch(productReadAccountEpoch, (_, __, cleanup) => {
  cleanup(() => active?.abort())
  receiver.value = ''
  void refresh()
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.wave-review { padding: 1.25rem; min-width: 0; }
button, input { padding: .45rem .6rem; }
a { margin-inline-start: 1rem; }
li { margin: .4rem 0; overflow-wrap: anywhere; }
</style>
