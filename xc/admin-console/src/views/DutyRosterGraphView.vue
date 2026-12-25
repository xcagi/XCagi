<template>
  <div class="duty-roster-graph-view page-content admin-screen" id="view-duty-roster-graph">
    <DutyRosterGraphPanel variant="page" :open="true" />
  </div>
</template>

<script lang="ts">
export default { name: 'DutyRosterGraphView' }
</script>

<script setup lang="ts">
import '../components/workflow/DutyRosterGraphPanel.css'
import DutyRosterGraphPanel from '../components/workflow/DutyRosterGraphPanel.vue'
</script>

<style scoped>
.duty-roster-graph-view {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  height: 100%;
  overflow: hidden;
  box-sizing: border-box;
  padding: 16px 20px;
  background: var(--admin-surface-sunken);
  color: var(--admin-text);
}
</style>
