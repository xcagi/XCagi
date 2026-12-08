<template>
  <section class="technology-workspace" :aria-busy="busy">
    <h1>{{ config?.name || '行业工作区' }}</h1>
    <p v-if="error" role="alert">{{ error }}</p>
    <nav aria-label="业务模块">
      <button v-for="item in config?.entities" :key="item.id" :disabled="busy" :aria-pressed="item.id === selected" @click="select(item.id)">{{ item.label }}</button>
    </nav>
    <template v-if="entity">
      <h2>{{ entity.label }}</h2>
      <form @submit.prevent="create">
        <label>业务编号<input v-model.trim="code" required maxlength="64" pattern="[A-Za-z0-9_\-]+" /></label>
        <label v-for="field in entity.fields" :key="field.key">
          {{ field.label }}
          <select v-if="field.type === 'enum'" v-model="values[field.key]" required>
            <option disabled value="">请选择</option>
            <option v-for="choice in field.choices" :key="choice" :value="choice">{{ label(choice) }}</option>
          </select>
          <input v-else v-model.trim="values[field.key]" :type="field.type === 'date' ? 'date' : 'text'" :inputmode="field.type === 'decimal' ? 'decimal' : 'text'" :placeholder="field.target ? '请输入' + entityLabel(field.target) + '编号' : undefined" required maxlength="4000" />
        </label>
        <button :disabled="busy">登记{{ entity.label }}</button>
      </form>
      <div class="records">
        <IndustryReferenceFilter :key="selected" :fields="entity.fields" :busy="busy"
          :active="filter" @filter="filterRecords" />
        <table>
          <thead><tr><th>编号</th><th v-for="field in entity.fields" :key="field.key">{{ field.label }}</th><th v-for="(_, metric) in entity.metrics" :key="metric">{{ label(metric) }}</th><th>状态</th><th>操作</th></tr></thead>
          <tbody><tr v-for="row in rows" :key="row.code">
            <td>{{ row.code }}</td><td v-for="field in entity.fields" :key="field.key">{{ field.type === 'enum' ? label(row.data[field.key]) : row.data[field.key] }}</td>
            <td v-for="(_, metric) in entity.metrics" :key="metric">{{ row.metrics[metric] ?? '无可计算数据' }}</td>
            <td>{{ label(row.status) }}</td>
            <td>
              <template v-if="row.supersession">
                <p>替代交付 {{ row.supersession.replacement_code }}</p>
                <p>{{ row.supersession.reason }} · 经办人 {{ row.supersession.actor_id }} · {{ row.supersession.recorded_at }}</p>
              </template>
              <template v-else>
                <button v-if="entity.statuses[row.stage + 1]" :disabled="busy" @click="advance(row)">转为{{ label(entity.statuses[row.stage + 1]) }}</button>
                <DeliverySupersessionForm v-if="entity.supersede_failed_drafts && row.status === 'prepared'"
                  :key="row.code + ':' + row.revision" :busy="busy" @submit="(replacement, reason) => supersede(row, replacement, reason)" />
              </template>
            </td>
          </tr></tbody>
        </table>
        <p v-if="!rows.length && !busy">暂无记录。</p>
        <button v-if="next" :disabled="busy" @click="perform(current => load(current, true))">加载更多</button>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import IndustryReferenceFilter from './IndustryReferenceFilter.vue'
import DeliverySupersessionForm from './DeliverySupersessionForm.vue'

type Field = { key: string; label: string; type: string; choices?: string[]; target?: string }
type Entity = { supersede_failed_drafts?: boolean; id: string; label: string; statuses: string[]; fields: Field[]; metrics: Record<string, unknown> }
type Supersession = { replacement_code: string; reason: string; actor_id: number; recorded_at: string }
type Row = { supersession?: Supersession; code: string; stage: number; status: string; revision: number; data: Record<string, string>; metrics: Record<string, string | null> }
const labels: Record<string, string> = {
  planned: '已计划', active: '进行中', accepted: '已验收', draft: '草稿', approved: '已批准', implemented: '已实施', in_progress: '研发中',
  reviewed: '已审核', executed: '已执行', verified: '已核验', prepared: '待提交', submitted: '已提交', registered: '已登记',
  evaluated: '已评测', available: '可用', retired: '已退役', validated: '已校验', queued: '已排队', running: '运行中', completed: '已完成',
  reconciled: '已核对', restricted: '已限制', published: '已发布', recorded: '已记录', matched: '已匹配', installed: '已安装',
  operational: '已投运', open: '待处理', assigned: '已分派', resolved: '已解决', scheduled: '待执行', performed: '已执行',
  created: '已创建', revoked: '已撤销', produced: '已制作', ready: '就绪', released: '已发行', confirmed: '已确认',
  inactive: '已停用', reported: '已报告', collected: '已采集', proposed: '已提议', closed: '已结题', archived: '已归档',
  amount: '计量费用', ctr: '点击率', cpa: '单次转化成本', conversion_rate: '转化率', pass: '通过', fail: '未通过',
}
const label = (key: string) => labels[key] ?? key
const props = defineProps<{ modId: string }>()
const config = ref<{ name: string; entities: Entity[] }>()
const selected = ref('')
const entity = computed(() => config.value?.entities.find(item => item.id === selected.value))
const entityLabel = (id: string) => config.value?.entities.find(item => item.id === id)?.label ?? id
const rows = ref<Row[]>([])
const next = ref<string | null>(null)
const filter = ref<Record<string, string>>({})
const code = ref('')
const values = ref<Record<string, string>>({})
const busy = ref(false)
const error = ref('')
let generation = 0
let controller = new AbortController()

async function request(path: string, init: RequestInit = {}) {
  const prefix = '/api/mod/' + encodeURIComponent(props.modId) + '/workspace'
  const response = await apiFetch(prefix + path, { ...init, signal: controller.signal })
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}))
    throw new Error(typeof problem.detail === 'string' ? problem.detail : '请求失败（' + response.status + '）')
  }
  return response.json()
}
async function perform(action: (current: number) => Promise<void>) {
  const current = generation
  busy.value = true
  error.value = ''
  try { await action(current) }
  catch (e) { if (current === generation) error.value = e instanceof Error ? e.message : '业务操作失败' }
  finally { if (current === generation) busy.value = false }
}
async function load(current: number, more = false) {
  const params = new URLSearchParams(filter.value)
  if (more && next.value) params.set('after', next.value)
  const data = await request('/' + selected.value + (params.size ? '?' + params.toString() : ''))
  if (current !== generation) return
  rows.value = more ? [...rows.value, ...data.records] : data.records
  next.value = data.next_after
}
function resetForm() {
  code.value = ''
  values.value = Object.fromEntries((entity.value?.fields ?? []).map(field => [field.key, '']))
}
function filterRecords(params: Record<string, string>) {
  filter.value = params
  rows.value = []
  next.value = null
  void perform(current => load(current))
}
function select(id: string) {
  filter.value = {}
  selected.value = id
  rows.value = []
  next.value = null
  resetForm()
  void perform(current => load(current))
}
function create() {
  return perform(async current => {
    await request('/' + selected.value, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: code.value, data: values.value }) })
    if (current !== generation) return
    resetForm()
    await load(current)
  })
}
function advance(row: Row) {
  return perform(async current => {
    await request('/' + selected.value + '/' + encodeURIComponent(row.code) + '/advance', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ revision: row.revision }) })
    if (current === generation) await load(current)
  })
}
function supersede(row: Row, replacement: string, reason: string) {
  if (busy.value || !entity.value?.supersede_failed_drafts) return
  void perform(async current => {
    await request('/deliveries/' + encodeURIComponent(row.code) + '/supersede', {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ revision: row.revision, replacement_code: replacement, reason }),
    })
    if (current === generation) await load(current)
  })
}
watch([() => props.modId, productReadAccountEpoch], (_, __, cleanup) => {
  generation++
  controller.abort()
  controller = new AbortController()
  const active = controller
  cleanup(() => active.abort())
  config.value = undefined
  filter.value = {}
  selected.value = ''
  rows.value = []
  next.value = null
  resetForm()
  void perform(async current => {
    const data = await request('')
    if (current !== generation) return
    config.value = data
    selected.value = data.entities[0]?.id || ''
    resetForm()
    if (selected.value) await load(current)
  })
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.technology-workspace { padding: 20px; min-width: 0; }
nav, form { display: flex; flex-wrap: wrap; gap: 12px; margin: 16px 0; align-items: end; }
label { display: grid; gap: 4px; }
button, input, select { padding: 8px; }
.records { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: 10px; border-bottom: 1px solid var(--xc-color-border); }
</style>
