<template>
  <details>
    <summary>关联已签收的替代交付</summary>
    <form @submit.prevent="submit">
      <label>已签收交付编号
        <input v-model.trim="replacement" required maxlength="64" pattern="[A-Za-z0-9_\-]+" :disabled="busy" />
      </label>
      <label>替代原因<input v-model.trim="reason" required maxlength="400" :disabled="busy" /></label>
      <button :disabled="busy || !replacement || !reason">确认关联</button>
    </form>
  </details>
</template>

<script setup lang="ts">
import { ref } from 'vue'
const props = defineProps<{ busy: boolean }>()
const emit = defineEmits<{ submit: [replacement: string, reason: string] }>()
const replacement = ref('')
const reason = ref('')
function submit() {
  if (!props.busy && replacement.value && reason.value) emit('submit', replacement.value, reason.value)
}
</script>
