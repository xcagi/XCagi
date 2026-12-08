<template>
  <form v-if="references.length" aria-label="关联单据查询" @submit.prevent="apply">
    <label>关联字段
      <select v-model="field" required :disabled="busy">
        <option v-for="item in references" :key="item.key" :value="item.key">{{ item.label }}</option>
      </select>
    </label>
    <label>关联单号 <input v-model.trim="code" required maxlength="64" pattern="[A-Za-z0-9_\-]+" :disabled="busy" /></label>
    <button :disabled="busy">查关联单据</button>
    <span v-if="active.ref_code">{{ references.find(item => item.key === active.ref_field)?.label }}：{{ active.ref_code }}</span>
    <button v-if="active.ref_code" type="button" :disabled="busy" @click="reset">显示全部</button>
  </form>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

type Field = {key: string; label: string; ref?: string; target?: string}
const props = defineProps<{fields: Field[]; busy: boolean; active: Record<string, string>}>()
const emit = defineEmits<{filter: [params: Record<string, string>]}>()
const references = computed(() => props.fields.filter(item => item.ref || item.target))
const field = ref('')
const code = ref('')
watch(references, items => { field.value = items[0]?.key || '' }, { immediate: true })

function apply() {
  if (field.value && code.value) emit('filter', {ref_field: field.value, ref_code: code.value})
}
function reset() {
  code.value = ''
  emit('filter', {})
}
</script>
