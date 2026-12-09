<script setup>
import { ref, watch } from 'vue'
import { sections, useCrmApi } from '../workspace'
const { read } = useCrmApi()

const props = defineProps({ resource: { type: String, required: true }, modelValue: Number })
const emit = defineEmits(['update:modelValue'])
const term = ref('')
const options = ref([])
const page = ref(1)
const total = ref(0)
const pending = ref(false)
const error = ref('')
let sequence = 0

async function load() {
  const seq = ++sequence
  pending.value = true
  options.value = []
  total.value = 0
  error.value = ''
  emit('update:modelValue', undefined)
  try {
    const result = await read('/' + props.resource, { q: term.value.trim(), page: page.value, per_page: 15 })
    if (sequence !== seq) return
    options.value = result.data
    total.value = result.total
  } catch (e) {
    if (sequence === seq) error.value = e.message
  } finally {
    if (sequence === seq) pending.value = false
  }
}
function search() { page.value = 1; load() }
function move(by) { page.value += by; load() }
watch(() => props.resource, () => { term.value = ''; search() }, { immediate: true })
</script>

<template>
  <div class="record-picker">
    <label>查找{{ sections[resource].singular }}
      <span class="inline-controls">
        <input v-model="term" type="search" placeholder="名称或关键词" @keydown.enter.prevent="search">
        <button type="button" @click="search">查找</button>
      </span>
    </label>
    <label>选择{{ sections[resource].singular }}
      <select :value="modelValue || ''" required :disabled="pending" @change="emit('update:modelValue', Number($event.target.value) || undefined)">
        <option disabled value="">{{ pending ? '正在查询…' : (options.length ? '选择一条记录' : '未找到记录') }}</option>
        <option v-for="option in options" :key="option.id" :value="option.id">
          {{ option.customer_name || option.name }}（#{{ option.id }}）
        </option>
      </select>
    </label>
    <div v-if="total > 15" class="inline-controls">
      <button type="button" :disabled="pending || page === 1" @click="move(-1)">上一页</button>
      <span>第 {{ page }} 页</span>
      <button type="button" :disabled="pending || page * 15 >= total" @click="move(1)">下一页</button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
  </div>
</template>
