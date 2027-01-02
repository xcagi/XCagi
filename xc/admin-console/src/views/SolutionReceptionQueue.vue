<template>
  <section aria-label="待接待及待授权的官网需求">
    <button type="button" :disabled="busy" @click="load(0)">读取待办需求</button>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="loaded && !items.length && !next">当前没有待处理的官网需求。</p>
    <ul v-if="items.length">
      <li v-for="item in items" :key="item.audit_code">
        {{ item.audit_code }} · {{ labels[item.stage] }}
        <RouterLink v-if="item.stage === 'assessed' || item.stage === 'approved' || item.stage === 'awaiting_quote_review'"
          :to="{ name: 'delivery-center', query: { solution: item.audit_code } }">查看并审批</RouterLink>
        <button v-else type="button" @click="$emit('select', item.audit_code)">选中此需求</button>
      </li>
    </ul>
    <button v-if="next" type="button" :disabled="busy" @click="load(next)">读取更早的需求</button>
  </section>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import api from '@/api/core'

type Stage = 'received' | 'assigned' | 'service_reviewed' | 'assessed' | 'approved' | 'awaiting_quote_review'
type Item = { audit_code: string; stage: Stage; public_contact?: boolean }
defineEmits<{ select: [code: string] }>()
const labels: Record<Stage, string> = {
  received: '待小X接单', assigned: '接待处理中', service_reviewed: '客服已核对', assessed: '生态伙伴已评估', approved: '方案已批准，待授权', awaiting_quote_review: '原报价已变更，待复核',
}
const items = ref<Item[]>([])
const next = ref(0)
const busy = ref(false)
const loaded = ref(false)
const error = ref('')
async function load(before: number) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const page = await api.get<{items: Item[]; next: number}>(`/api/xcmax/market-proxy/enterprise-solutions/queue/${before}`)
    const solutions = page.items.filter(item => !item.public_contact)
    items.value = before ? [...items.value, ...solutions] : solutions
    next.value = page.next
    loaded.value = true
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '需求队列暂不可用。'
  } finally { busy.value = false }
}
</script>
