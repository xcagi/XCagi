<template>
  <section aria-label="流程与配置清单">
    <h4>流程与配置清单</h4>
    <p v-if="receipt?.recorded_at">桌面配置回执 · {{ new Date(receipt.recorded_at).toLocaleString('zh-CN') }}</p>
    <ol>
      <li v-for="(step, si) in manifest.steps" :key="si">
        <strong>{{ step.action }}</strong>
        <ul>
          <li v-for="(item, ii) in step.items" :key="ii">
            {{ item.status === 'ready' ? kinds[item.kind] : '实施范围' }} · {{ item.name }}
            <template v-if="item.status === 'ready'">（{{ item.package_id }} · v{{ item.version }}）</template>
            <span v-else> · 配置与交付方式待确认</span>
            <span v-if="results.get(si + '/' + ii)"> · {{ results.get(si + '/' + ii) }}</span>
          </li>
        </ul>
      </li>
    </ol>
  </section>
</template>

<script lang="ts">
export type SolutionItem = {
  kind: 'foundation' | 'system' | 'industry' | 'custom' | 'employee'
  status: 'ready' | 'pending_custom'
  name: string
  package_id?: string
  version?: string
  sha256?: string
}
export type SolutionManifest = { steps: { action: string; items: SolutionItem[] }[] }
export type SolutionReceipt = { recorded_at?: string; items: { step_index: number; item_index: number; status: string; detail: string }[] }
</script>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ manifest: SolutionManifest; receipt?: SolutionReceipt | null }>()
const kinds = { foundation: '基础 Mod', system: '系统 Mod', industry: '行业 Mod', custom: '定制 Mod', employee: 'AI 员工' }
const labels: Record<string, string> = {
  verified: '桌面已核验配置', failed: '配置失败', pending: '待配置', pending_custom: '覆盖方式待确认',
}
const results = computed(() => new Map((props.receipt?.items || []).map(row => [
  row.step_index + '/' + row.item_index,
  row.status === 'pending_custom' && row.detail === '待定制交付签名版本。'
    ? labels.pending_custom : [labels[row.status] || '待核对', row.detail].filter(Boolean).join(' · '),
])))
</script>
