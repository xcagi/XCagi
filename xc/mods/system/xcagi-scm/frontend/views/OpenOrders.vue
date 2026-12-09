<script setup>
import { onBeforeUnmount, ref, watch } from 'vue'

const props = defineProps({ sdk: Object, productId: Number })
const pageSize = 20
const page = ref(1)
const total = ref(0)
const orders = ref([])
const loading = ref(false)
const error = ref('')
let sequence = 0

async function load(nextPage = 1) {
  const current = ++sequence
  page.value = nextPage
  orders.value = []
  total.value = 0
  loading.value = true
  error.value = ''
  try {
    const result = await props.sdk.request('/products/' + props.productId + '/open-orders?page=' + nextPage + '&per_page=' + pageSize)
    if (!result.ok) throw Error()
    const body = await result.json()
    if (body.success !== true || !Array.isArray(body.data) || !Number.isSafeInteger(body.total)) throw Error()
    if (current !== sequence || props.sdk.signal.aborted) return
    const lastPage = Math.max(1, Math.ceil(body.total / pageSize))
    if (nextPage > lastPage) return load(lastPage)
    orders.value = body.data
    total.value = body.total
  } catch {
    if (current === sequence && !props.sdk.signal.aborted) error.value = '采购订单明细读取失败。'
  } finally {
    if (current === sequence && !props.sdk.signal.aborted) loading.value = false
  }
}
watch(() => props.productId, () => load(), { immediate: true })
onBeforeUnmount(() => { sequence++ })
</script>

<template>
  <div class="scm-orders">
    <h3>在途采购明细</h3>
    <p v-if="loading" role="status">正在读取订单行…</p>
    <p v-else-if="error" role="alert">{{ error }} <button type="button" @click="load(page)">重试</button></p>
    <p v-else-if="!total">没有已审核且尚待收货的采购明细。</p>
    <template v-else>
      <div class="scm-scroll">
        <table><thead><tr>
          <th scope="col">采购单 / 订单行</th><th scope="col">供应商</th><th scope="col">交货日期</th>
          <th scope="col">订单数量</th><th scope="col">已收</th><th scope="col">待收</th><th scope="col">订单单位</th>
        </tr></thead><tbody><tr v-for="line in orders" :key="line.line_id">
          <th scope="row">{{ line.order_no }}<small>行 #{{ line.line_id }}</small></th><td>{{ line.supplier_name || '—' }}</td>
          <td>{{ line.delivery_date || '未约定' }} <strong v-if="line.overdue" class="scm-overdue">已逾期</strong></td>
          <td>{{ line.ordered_quantity }}</td><td>{{ line.received_quantity }}</td><td>{{ line.open_quantity }}</td><td>{{ line.unit || '未设置' }}</td>
        </tr></tbody></table>
      </div>
      <nav v-if="total > pageSize" aria-label="订单行翻页">
        <button type="button" :disabled="page <= 1" @click="load(page - 1)">上一页明细</button>
        <span>第 {{ page }} / {{ Math.ceil(total / pageSize) }} 页</span>
        <button type="button" :disabled="page * pageSize >= total" @click="load(page + 1)">下一页明细</button>
      </nav>
    </template>
  </div>
</template>
