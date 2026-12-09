<script setup lang="ts">
import { VueFlow } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import { MiniMap } from '@vue-flow/minimap'
import type { Deref } from './dutyRosterTypes'
import { HEALTH_LABEL, LLM_ACT_LABEL, RUN_STATUS_LABEL } from './dutyRosterConstants'
import type { HealthLv, LlmActLv, RunNodeStatus } from './dutyRosterTypes'
import type { DutyLoopCore } from './useDutyLoopCore'
import type { DutyRosterState } from './useDutyRosterState'
import type { DutyWorkshop } from './useDutyWorkshop'

defineProps<{
  flowNodes: Deref<DutyRosterState['flowNodes']>
  flowEdges: Deref<DutyRosterState['flowEdges']>
  flowBgPatternColor: string
  miniMapMaskColor: string
  nodeLoopActive: Deref<DutyLoopCore['nodeLoopActive']>
  handleNodeClick: Deref<DutyWorkshop['onNodeClick']>
}>()
</script>

<template>
              <VueFlow
                id="admin-duty-graph"
                :nodes="flowNodes"
                :edges="flowEdges"
                :nodes-connectable="false"
                :elements-selectable="true"
                :min-zoom="0.1"
                :elevate-edges-on-select="false"
                fit-view-on-init
                class="dg-flow"
                style="width: 100%; height: 100%;"
                @node-click="handleNodeClick"
              >
                <Background :pattern-color="flowBgPatternColor" :gap="24" />
                <Controls position="bottom-left" />
                <MiniMap position="top-right" :mask-color="miniMapMaskColor" />
                <!-- 六部门 / 物理分区：父级 group 容器 -->
                <template #node-group="{ label }">
                  <div class="dg-group-node">
                    <span class="dg-group-node__label">{{ label }}</span>
                  </div>
                </template>

                <!-- Custom node: health dot -->
                <template #node-default="{ data, label }">
                  <div class="dg-node-inner" :class="{ 'dg-node-inner--workshop': data?.isWorkshop, 'dg-node-inner--loop': nodeLoopActive(data) }">
                    <span class="dg-node-label" :title="String(label || '')">{{ label }}</span>
                    <span v-if="data?.isWorkshop" class="dg-node-workshop-kind">
                      {{ data.workshop?.kind === 'gear' ? '档位' : '页面' }}
                    </span>
                    <span v-if="!data?.isWorkshop" class="dg-node-dots">
                      <!-- Health dot -->
                      <span
                        v-if="data?.healthLevel && data.healthLevel !== 'unknown'"
                        class="dg-node-dot"
                        :style="{ background: data.healthColor }"
                        :title="HEALTH_LABEL[data.healthLevel as HealthLv]"
                      />
                      <!-- LLM activation dot (Phase 4) -->
                      <span
                        v-if="data?.llmActLevel && data.llmActLevel !== 'unknown'"
                        class="dg-node-dot dg-node-dot--llm"
                        :style="{ background: data.llmActColor }"
                        :title="LLM_ACT_LABEL[data.llmActLevel as LlmActLv]"
                      />
                      <!-- Capability dot -->
                      <span
                        v-if="data?.capLevel && data.capLevel !== 'unknown'"
                        class="dg-node-dot dg-node-dot--cap"
                        :style="{ background: data.capColor }"
                        :title="data.capLevel === 'executable' ? '可执行' : '不可执行'"
                      />
                      <!-- Graph-run dot -->
                      <span
                        v-if="data?.runStatus && data.runStatus !== 'idle'"
                        class="dg-node-dot dg-node-dot--run"
                        :style="{ background: data.runStatusColor }"
                        :title="RUN_STATUS_LABEL[data.runStatus as RunNodeStatus]"
                      />
                      <!-- Self-evolution loop participation dot -->
                      <span
                        v-if="nodeLoopActive(data)"
                        class="dg-node-dot dg-node-dot--loop"
                        title="正在参与自进化 Loop"
                      />
                    </span>
                    <router-link
                      v-if="data?.taskSnapshot"
                      class="dg-node-task nodrag nopan"
                      :data-state="data.taskSnapshot.officeState"
                      :title="data.taskSnapshot.hintLine || data.taskSnapshot.stage"
                      :to="{ name: 'employee-workbench', query: { employee: data.id, task: data.taskSnapshot.taskId } }"
                      @click.stop
                    >{{ data.taskSnapshot.stage }}</router-link>
                  </div>
                </template>
              </VueFlow>

              <!-- ── 客户端车间详情（仅管理端） ───────────────────────────── -->
</template>
