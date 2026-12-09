<template>
  <div class="advisor-solution-cards" aria-label="方案摘要与配置清单">
    <section v-if="summary.length" class="advisor-summary-card">
      <h4>方案摘要</h4>
      <dl>
        <template v-for="item in summary" :key="item.label">
          <dt>{{ item.label }}</dt>
          <dd>{{ item.text }}</dd>
        </template>
      </dl>
    </section>
    <section v-if="steps.length" class="advisor-summary-card">
      <h4>实施范围 <small>共 {{ steps.length }} 项</small></h4>
      <ol>
        <li v-for="(step, index) in steps.slice(0, 3)" :key="index">{{ step }}</li>
      </ol>
      <p v-if="steps.length > 3" class="advisor-card-more">另有 {{ steps.length - 3 }} 项，详见对话中的实施明细。</p>
    </section>
    <section v-if="groups.length" class="advisor-summary-card">
      <h4>系统配置清单</h4>
      <div v-for="group in groups" :key="group.label" class="advisor-config-group">
        <h5>{{ group.label }}</h5>
        <ul>
          <li v-for="(item, index) in group.items.slice(0, 2)" :key="index">{{ item }}</li>
        </ul>
        <p v-if="group.items.length > 2" class="advisor-card-more">另有 {{ group.items.length - 2 }} 项，查看完整系统配置。</p>
      </div>
    </section>
    <section v-if="costs.length" class="advisor-summary-card">
      <h4>费用与预算 <small>初步估算</small></h4>
      <ul>
        <li v-for="(item, index) in costs" :key="index">{{ item }}</li>
      </ul>
      <p class="advisor-card-more">正式报价及购买授权另行确认。</p>
    </section>
    <p v-if="!summary.length && !steps.length && !groups.length && !costs.length" class="advisor-card-more">
      完整方案已保留在对话中。当前版本暂无可单独提取的方案清单。
    </p>
    <p v-else class="advisor-card-more">此处仅展示要点，完整方案与原始业务需求仍保留，不改变正式报价及交付范围。</p>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { configurationView } from './configurationView'

const props = defineProps<{ content: string }>()
const configMarker = '\n## 系统配置清单\n'
const detailsMarker = '\n## 实施明细\n'
const summaryLabels = ['建议做什么', '您可以这样验收', '后续安排']
const configLabels = ['标准基础系统', '目录状态', '本次选配', '待确认范围', '工期参考', '基础 MOD', '系统 MOD', '行业 MOD', '定制 MOD', 'AI 员工', '待补充的业务能力']

// A display-only projection of server-authored sections. Never use preview
// text as the requirements, pricing, or installation manifest.
function compactText(value: string): string {
  const text = value.replace(/\[([^\]]+)\]\(\/market\/catalog\/[^)\s]+\)/g, '$1')
    .replace(/\\([\\\x60*_{}\[\]()<>#!|])/g, '$1').trim()
  const chars = Array.from(text)
  return chars.length > 160 ? chars.slice(0, 160).join('') + '…' : text
}
const normalized = computed(() => props.content.replace(/\r\n/g, '\n'))
const intro = computed(() => {
  const value = normalized.value
  const markers = [value.indexOf(configMarker), value.indexOf(detailsMarker)].filter(index => index >= 0)
  return (markers.length ? value.slice(0, Math.min(...markers)) : value).split('\n')
})
const summary = computed(() => summaryLabels.flatMap(label => {
  const prefix = '**' + label + '**'
  const line = intro.value.find(value => value.startsWith(prefix))
  const text = line ? compactText(line.slice(prefix.length)) : ''
  return text ? [{ label, text }] : []
}))
const costs = computed(() => {
  const lines = intro.value
  const start = lines.findIndex(line => line.trim() === '**费用与预算（初步估算）**')
  if (start < 0) return []
  const values: string[] = []
  for (const line of lines.slice(start + 1)) {
    if (line.startsWith('**') || line.startsWith('## ')) break
    if (line.startsWith('- ') && !line.includes('展开「实施明细」')) values.push(compactText(line.slice(2)))
  }
  return values
})
const groups = computed(() => {
  const value = normalized.value
  const start = value.indexOf(configMarker)
  const details = value.indexOf(detailsMarker, start + configMarker.length)
  if (start < 0 || details <= start) return []
  const configuration = configurationView(value.slice(start + configMarker.length, details))
  const result: { label: string; items: string[] }[] = []
  let current: { label: string; items: string[] } | undefined
  for (const line of configuration.summary.split('\n')) {
    const heading = line.match(/^\*\*(.+)\*\*$/)?.[1]
    if (heading) {
      current = configLabels.includes(heading) ? { label: heading, items: [] } : undefined
      if (current) result.push(current)
    } else if (line.startsWith('- ') && current) {
      current.items.push(compactText(line.slice(2)))
    } else if (line.trim()) {
      current = undefined
    }
  }
  return result.filter(group => group.items.length)
})
const steps = computed(() => {
  const value = normalized.value
  const start = value.indexOf(detailsMarker)
  if (start < 0) return []
  const lines = value.slice(start + detailsMarker.length).split('\n')
  const headings = lines.flatMap(line => {
    const match = line.match(/^\*\*(\d+)\.\s+(.+)\*\*$/)
    return match ? [compactText(match[2])] : []
  })
  // Older replies used numbered lists instead of bold step headings.
  return headings.length ? headings : lines.flatMap(line => {
    const match = line.match(/^\d+\.\s+(.+)$/)
    return match ? [compactText(match[1])] : []
  })
})
</script>

<style scoped>
.advisor-solution-cards { display: grid; gap: 10px; min-width: 0; margin: 0 0 12px; }
.advisor-summary-card { padding: 12px; border: 1px solid #e3e7ec; border-radius: 8px; background: #f8fafc; min-width: 0; overflow-wrap: anywhere; }
.advisor-summary-card h4 { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin: 0 0 8px; font-size: 14px; color: #172b43; }
.advisor-summary-card h4 small { font-size: 11px; color: #526176; font-weight: 400; }
.advisor-summary-card dl { margin: 0; }
.advisor-summary-card dt, .advisor-config-group h5 { margin: 8px 0 3px; font-size: 12px; font-weight: 600; color: #526176; }
.advisor-summary-card dd { margin: 0; }
.advisor-summary-card dd, .advisor-summary-card li { font-size: 13px; line-height: 1.55; color: #273344; }
.advisor-summary-card ul, .advisor-summary-card ol { margin: 0; padding-left: 17px; }
.advisor-summary-card li + li { margin-top: 4px; }
.advisor-config-group + .advisor-config-group { border-top: 1px solid #e3e7ec; margin-top: 8px; padding-top: 2px; }
.advisor-solution-cards .advisor-card-more { margin: 4px 0 0; font-size: 12px; color: #526176; line-height: 1.5; }
</style>
