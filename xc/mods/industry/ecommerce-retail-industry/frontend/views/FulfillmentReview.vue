<template>
  <section class="fulfillment-review">
    <h1>履约差异核对</h1>
    <p>仅核对本企业在包裹履约核销中登记的原始回执，不代表平台订单或库存、退款、结算已核验。不同单位分别汇总。</p>
    <form @submit.prevent="refresh">
      <label>平台履约单号 <input v-model.trim="input" maxlength="200" placeholder="留空核对全部" /></label>
      <button :disabled="busy">核对 / 刷新</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="busy" role="status">正在读取原始回执…</p>
    <template v-else-if="report">
      <h2>当前筛选的全部数量</h2>
      <p v-if="!report.unit_totals.length">暂无已登记交接单。</p>
      <ul>
        <li v-for="row in report.unit_totals" :key="row.unit">
          {{ row.unit }}：{{ row.dispatches }} 笔交接，{{ row.pending_dispatches }} 笔待确认；
          应交 {{ row.expected }}，验收 {{ row.accepted }}，原差异 {{ row.rejected }}，待确认 {{ row.outstanding }}；
          {{ row.unresolved_receipts }} 笔差异未处置。
        </li>
      </ul>
      <h2>待确认交接单（当前页）</h2>
      <p v-if="!report.pending_dispatches.length">当前页没有待确认交接单。</p>
      <ul>
        <li v-for="row in report.pending_dispatches" :key="row.dispatch_code">
          {{ row.source_ref }} · 交接单 {{ row.dispatch_code }} · {{ row.subject }} · {{ row.receiver }} ·
          应交 {{ row.expected }}，已验收 {{ row.accepted }}，原差异 {{ row.rejected }}，待确认 {{ row.outstanding }} {{ row.unit }} ·
          登记 {{ row.created_at }} UTC
        </li>
      </ul>
      <button v-if="report.next_pending_after !== null" @click="load(cursor, report.next_pending_after)">待确认下一页</button>
      <button v-if="pendingCursor" @click="load(cursor, '')">待确认返回第一页</button>
      <h2>未处置差异（当前页）</h2>
      <p v-if="!report.unresolved.length">当前页没有未处置差异。</p>
      <ul>
        <li v-for="row in report.unresolved" :key="row.dispatch_code + ':' + row.receipt_code">
          {{ row.source_ref }} · 交接单 {{ row.dispatch_code }} · 回执 {{ row.receipt_code }} ·
          凭证 {{ row.evidence }} · 差异 {{ row.rejected }} {{ row.unit }} · {{ row.reason }} · {{ row.recorded_at }} UTC
        </li>
      </ul>
      <button v-if="report.next_after !== null" @click="load(report.next_after, pendingCursor)">差异下一页</button>
      <button v-if="cursor > 0" @click="load(0, pendingCursor)">差异返回第一页</button>
    </template>
    <p><RouterLink to="/mod/ecommerce-retail-industry/handover">返回原包裹履约核销登记及处置</RouterLink></p>
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'

type Totals = {unit: string; dispatches: number; pending_dispatches: number; unresolved_receipts: number; expected: string; accepted: string; rejected: string; outstanding: string}
type Entry = {dispatch_code: string; source_ref: string; unit: string; receipt_code: string; evidence: string; rejected: string; reason: string; recorded_at: string}
type Pending = {dispatch_code: string; source_ref: string; subject: string; receiver: string; created_at: string; unit: string; expected: string; accepted: string; rejected: string; outstanding: string}
type Report = {unit_totals: Totals[]; unresolved: Entry[]; next_after: number | null; pending_dispatches: Pending[]; next_pending_after: string | null}
const input = ref('')
const filter = ref('')
const cursor = ref(0)
const pendingCursor = ref('')
const report = ref<Report>()
const busy = ref(false)
const error = ref('')
let active = new AbortController()
async function load(after: number, pendingAfter = '') {
  active.abort()
  active = new AbortController()
  const signal = active.signal
  busy.value = true
  report.value = undefined
  error.value = ''
  try {
    const query = new URLSearchParams({ source_ref: filter.value, after: String(after), pending_after: pendingAfter })
    const res = await apiFetch('/api/mod/ecommerce-retail-industry/fulfillment-review?' + query, { signal })
    if (!res.ok) {
      const problem = await res.json().catch(() => ({}))
      throw new Error(typeof problem.detail === 'string' ? problem.detail : '核对失败（' + res.status + '）')
    }
    const data: Report = await res.json()
    signal.throwIfAborted()
    if (!data || !Array.isArray(data.pending_dispatches)
      || !(data.next_pending_after === null || typeof data.next_pending_after === 'string')) {
      throw new Error('当前应用版本不支持待确认明细，请更新应用后重试。')
    }
    report.value = data
    cursor.value = after
    pendingCursor.value = pendingAfter
  } catch (problem) {
    if (!signal.aborted) error.value = problem instanceof Error ? problem.message : '核对失败'
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
function refresh() {
  filter.value = input.value
  return load(0)
}
watch(productReadAccountEpoch, (_, __, cleanup) => {
  input.value = ''
  filter.value = ''
  cursor.value = 0
  pendingCursor.value = ''
  cleanup(() => active.abort())
  void load(0)
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.fulfillment-review { padding: 1.25rem; min-width: 0; }
form { display: flex; gap: .75rem; flex-wrap: wrap; align-items: end; }
label { display: grid; gap: .25rem; }
li { margin: .5rem 0; overflow-wrap: anywhere; }
button, input { padding: .45rem .6rem; }
</style>
