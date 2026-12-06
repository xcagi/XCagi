<template>
  <i class="fa tool-status-icon" :class="[`is-${state}`, stepStateIcon(state)]" aria-hidden="true"></i>
</template>

<script setup lang="ts">
import { stepStateIcon, type ToolStatus } from '@/utils/agentStepChain'

defineProps<{ state: ToolStatus }>()
</script>

<style scoped>
.tool-status-icon.is-running {
  color: var(--art-blue, var(--asc-blue, #2563eb));
  animation-duration: 1s;
}
.tool-status-icon.is-success {
  color: var(--art-green, var(--asc-green, #16a36a));
}
.tool-status-icon:is(.is-failed, .is-blocked) {
  color: var(--art-red, var(--asc-red, #dc3b3b));
}
.tool-status-icon:is(.is-waiting, .is-paused, .is-unknown, .is-partial, .is-deferred) {
  color: var(--art-amber, var(--asc-amber, #b45309));
}
@media (prefers-reduced-motion: reduce) {
  .tool-status-icon.fa-spin {
    animation: none;
  }
}
</style>
