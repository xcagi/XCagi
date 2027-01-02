<script setup>
import { ref, watch } from 'vue'
import { activeOpportunity, useCrmApi } from '../workspace'
const { read, write } = useCrmApi()

const props = defineProps({ row: { type: Object, required: true }, canQuote: Boolean })
const emit = defineEmits(['revise', 'confirmed', 'close'])
const quotes = ref([])
const current = ref(null)
const error = ref('')
const loading = ref(false)
const confirming = ref(null)
const busy = ref(false)
const base = () => '/opportunities/' + props.row.id
let request = 0
async function load() {
  const token = ++request
  quotes.value = []; current.value = null; error.value = ''; confirming.value = null
  loading.value = true
  try {
    const [history, latest] = await Promise.all([read(base() + '/quotes'), read(base() + (props.canQuote && props.row.stage === 'won' ? '/quote?settlement=true' : '/quote'))])
    if (token !== request) return
    quotes.value = history.data; current.value = latest.data
  } catch (e) { if (token === request) error.value = e.message }
  finally { if (token === request) loading.value = false }
}
async function confirmVersion() {
  if (busy.value || !confirming.value) return
  busy.value = true; error.value = ''
  try {
    const response = await write(base() + '/quotes/' + confirming.value.version + '/confirm', {
      order_id: confirming.value.id, quote_digest: confirming.value.quote_digest,
    })
    emit('confirmed', response.data)
  } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
watch(() => props.row.id, load, { immediate: true })
const quoteState = { draft: '草稿', quote: '已报价', sent: '已发送', confirmed: '已确认', cancel: '已取消' }
</script>
<template>
  <section class="editor">
    <header><h3>{{ row.name }} · 报价版本</h3><button type="button" :disabled="busy" @click="emit('close')">关闭</button></header>
    <p v-if="loading">正在读取报价…</p>
    <p v-if="error" class="error" role="alert">{{ error }} <button @click="load">刷新报价</button></p>
    <div v-if="current" class="quote-details">
      <h4>当前采用版本 V{{ current.version }} · {{ current.order_no }}</h4>
      <p v-if="current.settlement">{{ current.settlement.payment_verified ? '已核实全额回款' : '未核实全额回款' }}
        <span v-if="current.settlement.repurchase_verified"> · 复购，前单 #{{ current.settlement.previous_paid_order_id }}</span>
      </p>
      <ul><li v-for="line in current.items" :key="line.id || line.product_name">{{ line.product_name }} · {{ line.quantity }} {{ line.unit }} × {{ line.unit_price }} {{ current.currency }}</li></ul>
      <button v-if="canQuote && activeOpportunity(row)" type="button" :disabled="busy" @click="emit('revise', current)">基于此版修订报价</button>
    </div>
    <div class="table-scroll" v-if="quotes.length"><table>
      <thead><tr><th>版本</th><th>ERP 单号</th><th>金额</th><th>状态</th><th>操作</th></tr></thead>
      <tbody><tr v-for="quote in quotes" :key="quote.version">
        <td>V{{ quote.version }}</td><td>{{ quote.order_no }}</td><td>{{ quote.currency }} {{ quote.total_amount }}</td><td>{{ quoteState[quote.state] || quote.state }}</td>
        <td><button v-if="canQuote && quote.quote_digest && activeOpportunity(row) && ['draft','quote','sent'].includes(quote.state)" type="button" :disabled="busy" @click="confirming = quote">选择此版成交</button></td>
      </tr></tbody>
    </table></div>
    <div v-if="confirming" class="notice" role="status">确认 V{{ confirming.version }}（{{ confirming.order_no }}）并将商机标记为赢单？其他未确认报价将取消。
      <div class="inline-controls"><button class="primary" :disabled="busy" @click="confirmVersion">确认成交</button><button :disabled="busy" @click="confirming = null">返回</button></div>
    </div>
  </section>
</template>
