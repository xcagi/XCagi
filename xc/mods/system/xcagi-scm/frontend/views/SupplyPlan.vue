<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import OpenOrders from './OpenOrders.vue'
import PurchaseDraft from './PurchaseDraft.vue'

const props = defineProps({ sdk: { type: Object, required: true } })
const pageSize = 30
const page = ref(1)
const total = ref(0)
const rows = ref([])
const loading = ref(true)
const error = ref('')
const selected = ref(null)
const draft = ref(null)
const canCreate = ref(false)
const note = ref(null)
const copyStatus = ref('')
let sequence = 0

// Quantity fields come from ERP as decimal strings. Keep their precision for procurement.
function quantity(value) {
  if (value == null) return '—'
  return String(value).replace(/(\.\d*?[1-9])0+$|\.0+$/, '$1')
}
function withUnit(value, unit) {
  return value == null ? '待核对' : quantity(value) + (unit ? ' ' + unit : '')
}
function handoff(row) {
  return [
    'SCM 补货核对 · ' + row.name + '（产品 #' + row.product_id + '）',
    '商品编码 ' + (row.product_code || '未设置'),
    '可用库存 ' + withUnit(row.current_quantity, row.unit),
    '补至目标尚需 ' + withUnit(row.suggest_quantity, row.unit),
    '同单位在途 ' + withUnit(row.open_quantity, row.unit),
    '其中逾期 ' + withUnit(row.overdue_quantity, row.unit),
    row.net_quantity == null ? '库存或采购单位待核对，暂缓下单' : '净补货建议 ' + withUnit(row.net_quantity, row.unit),
  ].join('\n')
}
function selectRow(row) {
  selected.value = row
  copyStatus.value = ''
}
async function copy() {
  const row = selected.value
  try {
    await navigator.clipboard.writeText(handoff(row))
    if (row === selected.value) copyStatus.value = '已复制核对单。'
  } catch {
    if (row !== selected.value) return
    await nextTick()
    note.value?.focus()
    note.value?.select()
    copyStatus.value = '请复制选中的核对单。'
  }
}
async function load(nextPage = 1) {
  const current = ++sequence
  loading.value = true
  error.value = ''
  rows.value = []
  total.value = 0
  canCreate.value = false
  selected.value = null
  page.value = nextPage
  let message = '供应链计划读取失败，请重新读取。'
  try {
    const response = await props.sdk.request('/plan?page=' + nextPage + '&per_page=' + pageSize)
    if (!response.ok) {
      if (response.status === 401 || response.status === 403) message = '当前账号无权读取供应链计划。'
      throw Error()
    }
    const body = await response.json()
    if (body.success !== true || !Array.isArray(body.data) || !Number.isSafeInteger(body.total) || body.total < 0) {
      message = '供应链数据格式异常，请重新读取。'
      throw Error()
    }
    if (current !== sequence || props.sdk.signal.aborted) return
    const lastPage = Math.max(1, Math.ceil(body.total / pageSize))
    if (nextPage > lastPage) return load(lastPage)
    canCreate.value = body.can_create === true
    total.value = body.total
    rows.value = body.data
  } catch (cause) {
    if (current === sequence && !props.sdk.signal.aborted) {
      error.value = cause instanceof TypeError ? '暂时无法连接供应链服务，请重新读取。' : message
    }
  } finally {
    if (current === sequence && !props.sdk.signal.aborted) loading.value = false
  }
}
onMounted(() => load())
onBeforeUnmount(() => { sequence++ })
</script>

<template>
  <main class="scm-plan">
    <header class="scm-bar">
      <div><h1>供应链补货计划</h1><p>按跨仓可用库存筛出低于安全库存的商品，抵扣已审核采购单的未收数量。</p></div>
      <button type="button" :disabled="loading" @click="load(page)">刷新计划</button>
    </header>

    <p v-if="loading" role="status">正在核对库存和在途订单…</p>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!total">当前没有低于安全库存的启用商品。</p>
    <section v-else aria-label="低库存商品">
      <header class="scm-bar"><h2>待核对商品</h2><span>共 {{ total }} 项</span></header>
      <div class="scm-scroll">
        <table>
          <thead><tr>
            <th scope="col">商品 / 单位</th><th scope="col">同单位可用库存</th><th scope="col">安全库存</th>
            <th scope="col">补至目标尚需</th><th scope="col">同单位在途</th><th scope="col">其中逾期</th>
            <th scope="col">净补货建议</th><th scope="col">操作</th>
          </tr></thead>
          <tbody><tr v-for="row in rows" :key="row.product_id">
            <th scope="row">{{ row.name }}<small>{{ row.product_code || ('#' + row.product_id) }} · {{ row.unit || '单位未设置' }}</small></th>
            <td>{{ quantity(row.current_quantity) }}</td><td>{{ quantity(row.min_stock) }}</td>
            <td>{{ quantity(row.suggest_quantity) }}</td><td>{{ quantity(row.open_quantity) }}</td>
            <td :class="{ 'scm-overdue': Number(row.overdue_quantity) > 0 }">{{ quantity(row.overdue_quantity) }}</td>
            <td><strong>{{ row.net_quantity == null ? '需核对单位' : quantity(row.net_quantity) }}</strong></td>
            <td><button type="button" @click="selectRow(row)">核对</button></td>
          </tr></tbody>
        </table>
      </div>
      <nav v-if="total > pageSize" aria-label="商品翻页">
        <button type="button" :disabled="page <= 1" @click="load(page - 1)">上一页</button>
        <span>第 {{ page }} / {{ Math.ceil(total / pageSize) }} 页</span>
        <button type="button" :disabled="page * pageSize >= total" @click="load(page + 1)">下一页</button>
      </nav>
    </section>

    <section v-if="selected" class="scm-detail" aria-label="采购核对单">
      <header class="scm-bar"><h2>{{ selected.name }} · 采购核对单</h2>
        <button type="button" @click="selected = null">关闭核对单</button>
      </header>
      <p v-if="selected.unmatched_unit_lines">有 {{ selected.unmatched_unit_lines }} 行库存或采购记录的计量单位待核对。请核实后刷新计划。</p>
      <p v-else-if="!selected.unit">请先为商品设置计量单位，再提交补货计划。</p>
      <p v-else-if="Number(selected.net_quantity) > 0 && !canCreate">可复制核对单交给有采购权限的同事跟进。</p>
      <p v-else-if="Number(selected.net_quantity) > 0">可按净补货建议选择供应商，核对单价后提交采购草稿。</p>
      <p v-else>现有在途采购已覆盖补货目标，可在「采购管理」跟进收货。</p>
      <textarea ref="note" readonly rows="7" aria-label="采购核对单内容" :value="handoff(selected)" />
      <button type="button" @click="copy">复制核对单</button>
      <span role="status">{{ copyStatus }}</span>
      <button v-if="canCreate && selected.unit && Number(selected.net_quantity) > 0 && !draft" type="button" @click="draft = selected">准备采购草稿</button>
      <OpenOrders :sdk="sdk" :product-id="selected.product_id" />
    </section>
    <PurchaseDraft v-if="draft" :sdk="sdk" :product="draft" @close="draft = null" @refresh="load(page)" />
  </main>
</template>
