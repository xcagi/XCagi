<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps({ sdk: Object, path: String, label: String, disabled: Boolean })
const selected = defineModel({ default: null })
const query = ref('')
const options = ref([])
const loading = ref(false)
const error = ref(false)
let sequence = 0

async function search() {
  const current = ++sequence
  selected.value = null
  options.value = []
  error.value = false
  loading.value = true
  try {
    const response = await props.sdk.request(props.path + '?q=' + encodeURIComponent(query.value.trim()))
    if (!response.ok) throw Error()
    const body = await response.json()
    if (!Array.isArray(body.data) || body.success === false) throw Error()
    if (current === sequence && !props.sdk.signal.aborted) options.value = body.data
  } catch {
    if (current === sequence && !props.sdk.signal.aborted) error.value = true
  } finally {
    if (current === sequence && !props.sdk.signal.aborted) loading.value = false
  }
}
onMounted(search)
onBeforeUnmount(() => { sequence++ })
</script>

<template>
  <div>
    <form novalidate @submit.prevent="search">
      <label>{{ label }}名称或编码 <input v-model="query" maxlength="200" type="search" :disabled="disabled"></label>
      <button type="submit" :disabled="disabled || loading">查找{{ label }}</button>
      <label>{{ label }} <select v-model="selected" required :disabled="disabled || loading">
        <option disabled :value="null">请选择</option>
        <option v-for="item in options" :key="item.id" :value="item.id">{{ item.name }}（{{ item.code || item.id }}）</option>
      </select></label>
    </form>
    <p v-if="error" role="alert">{{ label }}读取失败，请核对权限后重试。</p>
    <p v-else-if="loading" role="status">正在读取{{ label }}…</p>
    <p v-else-if="!options.length">没有匹配的启用{{ label }}。</p>
  </div>
</template>
