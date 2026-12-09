<script setup lang="ts">
import type { CollapsibleRootEmits, CollapsibleRootProps } from 'reka-ui'
import type { HTMLAttributes } from 'vue'
import { CollapsibleRoot } from 'reka-ui'
import { computed, ref } from 'vue'

const props = withDefaults(defineProps<CollapsibleRootProps & { class?: HTMLAttributes['class'] }>(), {
  open: undefined,
})
const emits = defineEmits<CollapsibleRootEmits>()
const localOpen = ref(props.defaultOpen ?? false)
const actualOpen = computed({
  get: () => props.open ?? localOpen.value,
  set: (value: boolean) => {
    if (props.open === undefined) localOpen.value = value
    emits('update:open', value)
  },
})
const forwarded = computed(() => {
  const delegated = { ...props }
  delete delegated.class
  delete delegated.open
  delete delegated.defaultOpen
  return delegated
})
</script>

<template>
  <CollapsibleRoot v-slot="slotProps" data-slot="trace-collapsible" v-bind="forwarded" v-model:open="actualOpen" :class="props.class">
    <slot v-bind="slotProps" />
  </CollapsibleRoot>
</template>
