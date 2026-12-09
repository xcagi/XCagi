<script setup>
import { onBeforeUnmount, ref } from 'vue'
import PurchaseLookup from './PurchaseLookup.vue'

const props = defineProps({ sdk: Object, product: Object })
const emit = defineEmits(['close', 'refresh'])
const supplierId = ref(null)
const warehouseId = ref(null)
const unitPrice = ref('')
const submitting = ref(false)
const payload = ref(null)
const receipt = ref('')
const state = ref('editing')
let active = true

function newId() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

async function submit() {
  if (submitting.value || !['editing', 'unknown'].includes(state.value)) return
  if (!payload.value) {
    if (!supplierId.value || !warehouseId.value || !unitPrice.value.trim()) return
    payload.value = {
      request_id: newId(), product_id: props.product.product_id, supplier_id: supplierId.value,
      warehouse_id: warehouseId.value,
      quantity: String(props.product.net_quantity), unit_price: unitPrice.value.trim(),
    }
  }
  const recovering = state.value === 'unknown'
  submitting.value = true
  receipt.value = ''
  try {
    const response = await props.sdk.request('/drafts', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload.value),
    })
    // HTTP 202 is also response.ok. Only a verified ERP draft and its number count as created.
    if (!active || props.sdk.signal.aborted) return
    if ([400, 401, 403, 404, 409, 422].includes(response.status)) {
      if (recovering && [404, 409].includes(response.status)) {
        state.value = 'reconcile'
        receipt.value = '未能确认原采购回执。请在采购管理中按原请求核对。'
        emit('refresh')
        return
      }
      state.value = 'rejected'
      if (response.status === 409) {
        receipt.value = '申请与当前计划或已有请求不一致，请核对采购记录及最新补货量。'
        emit('refresh')
      } else if ([401, 403].includes(response.status)) receipt.value = '无权提交采购草稿，请核对账号和权限。'
      else if (response.status === 404) receipt.value = '供应商、仓库或商品已不可用，请重新选择。'
      else receipt.value = '采购申请未通过校验，请核对数量、供应商和单价。'
      return
    }
    const body = await response.json()
    if (!active || props.sdk.signal.aborted) return
    if (response.ok && response.status !== 202 && body.success === true && body.data?.status === 'draft' && body.data?.id && body.data?.order_no) {
      state.value = 'created'
      receipt.value = body.deduplicated === true
        ? '已找回原采购申请的创建回执，采购单号 ' + body.data.order_no + '。可在采购管理中查看当前状态。'
        : 'ERP 采购草稿已创建：' + body.data.order_no + '。审核后计入在途采购。'
      emit('refresh')
    } else if (response.status === 202 && (body.pending_approval === true || body.execution_state === 'waiting_approval')) {
      state.value = 'pending'
      receipt.value = '采购申请待审批。请到审批中心跟进。'
      if (body.approval_request_id) receipt.value += ' 审批编号 ' + body.approval_request_id
    } else {
      state.value = 'reconcile'
      receipt.value = '采购结果待核对。请在采购管理中核对原请求。'
    }
    const runId = body.run_id || body.data?.run_id
    if (typeof runId === 'string' && runId) receipt.value += ' 执行编号 ' + runId
  } catch {
    if (active && !props.sdk.signal.aborted) {
      state.value = 'unknown'
      receipt.value = '采购回执未确认。请先在采购管理中核对记录。'
    }
  } finally {
    if (active) submitting.value = false
  }
}
onBeforeUnmount(() => { active = false })
</script>

<template>
  <section aria-label="采购草稿" class="scm-draft">
    <header class="scm-bar"><h2>{{ product.name }} · 采购草稿</h2>
      <button v-if="!submitting" type="button" @click="emit('close')">关闭草稿面板</button>
    </header>
    <p>采购数量 {{ product.net_quantity }} {{ product.unit }} · 产品 #{{ product.product_id }}</p>
    <template v-if="state === 'editing'">
      <PurchaseLookup v-model="supplierId" :sdk="sdk" path="/suppliers" label="供应商" :disabled="submitting" />
      <PurchaseLookup v-model="warehouseId" :sdk="sdk" path="/warehouses" label="收货仓库" :disabled="submitting" />
      <form @submit.prevent="submit">
        <label>采购单价（元） <input v-model="unitPrice" type="text" inputmode="decimal" required pattern="[0-9]{1,14}([.][0-9]{1,4})?" title="整数最多 14 位，小数最多 4 位" :disabled="submitting"></label>
        <button :disabled="submitting || !supplierId || !warehouseId || !unitPrice.trim()" type="submit">{{ submitting ? '提交中…' : '确认提交采购草稿' }}</button>
      </form>
    </template>
    <p v-if="receipt" role="status">{{ receipt }}</p>
    <p v-if="payload && state !== 'editing'">原请求编号 <code>{{ payload.request_id }}</code></p>
    <button v-if="state === 'unknown'" type="button" :disabled="submitting" @click="submit">用原请求重试</button>
  </section>
</template>
