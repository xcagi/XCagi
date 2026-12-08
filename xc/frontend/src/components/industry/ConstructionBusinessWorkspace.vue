<template>
  <section class="industry-workspace">
    <h1>{{ config?.name || '行业工作区' }}</h1>
    <p>行业专属记录。ERP 编号仅作关联登记，不会自动签约、出库或入账。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <nav v-if="config" aria-label="业务模块">
      <button v-for="item in config.sections" :key="item.id" :disabled="busy" @click="select(item.id)">{{ item.label }}</button>
    </nav>
    <template v-if="section">
      <h2>{{ section.label }}</h2>
      <form @submit.prevent="create">
        <label>业务编号 <input v-model.trim="code" required maxlength="64" pattern="[A-Za-z0-9_\-]+" /></label>
        <label>名称 <input v-model.trim="title" required maxlength="200" /></label>
        <label v-for="field in section.fields" :key="field.key">
          {{ field.label }}
          <select v-if="field.type === 'choice'" v-model="values[field.key]" required>
            <option disabled value="">请选择</option><option v-for="value in field.choices" :key="value">{{ value }}</option>
          </select>
          <input v-else v-model.trim="values[field.key]" required :type="field.type === 'datetime' ? 'datetime-local' : field.type === 'date' ? 'date' : 'text'" maxlength="1000" />
        </label>
        <button :disabled="busy">登记记录</button>
      </form>
      <div class="records">
        <IndustryReferenceFilter :key="selected" :fields="section.fields" :busy="busy"
          :active="filter" @filter="filterRecords" />
        <table>
          <thead><tr><th>编号</th><th>名称</th><th v-for="field in section.fields" :key="field.key">{{ field.label }}</th><th>状态</th><th>操作</th></tr></thead>
          <tbody><tr v-for="row in rows" :key="row.code">
            <td>{{ row.code }}</td><td>{{ row.title }}</td>
            <td v-for="field in section.fields" :key="field.key">{{ field.type === 'datetime' ? new Date(row.data[field.key]).toLocaleString() : row.data[field.key] }}</td>
            <td>{{ row.stage === -1 ? '已撤销' : section.states[row.stage] }}</td>
            <td><button v-if="row.stage >= 0 && row.stage + 1 < section.states.length" :disabled="busy" @click="transition(row, 'advance')">{{ section.states[row.stage + 1] }}</button>
              <button v-if="section.allow_cancel_booking && row.stage === 0" :disabled="busy" @click="transition(row, 'cancel')">撤销记录</button>
            </td>
          </tr></tbody>
        </table>
        <p v-if="!rows.length && !busy">暂无记录。</p>
        <button v-if="next" :disabled="busy" @click="load(true)">加载更多</button>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import IndustryReferenceFilter from './IndustryReferenceFilter.vue'

type Field = { key: string; label: string; type: string; ref?: string; choices?: string[] }
type Section = { id: string; label: string; states: string[]; fields: Field[]; allow_cancel_booking?: boolean }
type Config = { name: string; sections: Section[] }
type Row = { code: string; title: string; stage: number; revision: number; data: Record<string, string> }
const props = defineProps<{ modId: string }>()
const config = ref<Config>()
const selected = ref('')
const section = computed(() => config.value?.sections.find(item => item.id === selected.value))
const rows = ref<Row[]>([])
const next = ref<string | null>(null)
const filter = ref<Record<string, string>>({})
const code = ref('')
const title = ref('')
const values = ref<Record<string, string>>({})
const busy = ref(false)
const error = ref('')
let generation = 0
let controller = new AbortController()
const endpoint = () => '/api/mod/' + encodeURIComponent(props.modId) + '/workspace'
async function request(path: string, init: RequestInit = {}) {
  const response = await apiFetch(endpoint() + path, { ...init, signal: controller.signal })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(typeof body?.detail === 'string' ? body.detail : '请求失败（' + response.status + '）')
  }
  return response.json()
}
async function run(action: (current: number) => Promise<void>) {
  const current = generation
  busy.value = true
  error.value = ''
  try { await action(current) }
  catch (e) { if (current === generation) error.value = e instanceof Error ? e.message : '业务操作失败' }
  finally { if (current === generation) busy.value = false }
}
async function readRows(current: number, more = false) {
  const params = new URLSearchParams(filter.value)
  if (more && next.value) params.set('after', next.value)
  const data = await request('/' + selected.value + (params.size ? '?' + params.toString() : ''))
  if (current !== generation) return
  rows.value = more ? [...rows.value, ...data.records] : data.records
  next.value = data.next_after
}
function load(more = false) { return run(current => readRows(current, more)) }
function filterRecords(params: Record<string, string>) {
  filter.value = params
  rows.value = []
  next.value = null
  void load()
}
function resetForm() {
  code.value = ''; title.value = ''; values.value = {}
  for (const field of section.value?.fields || []) values.value[field.key] = ''
}
function select(id: string) {
  filter.value = {}
  selected.value = id; rows.value = []; next.value = null; resetForm()
  void load()
}
function create() {
  return run(async current => {
    const data = { ...values.value }
    for (const field of section.value?.fields || []) {
      if (field.type === 'datetime') data[field.key] = new Date(data[field.key]).toISOString()
    }
    await request('/' + selected.value, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: code.value, title: title.value, data }) })
    if (current !== generation) return
    resetForm(); await readRows(current)
  })
}
function transition(row: Row, action: 'advance' | 'cancel') {
  return run(async current => {
    await request('/' + selected.value + '/' + encodeURIComponent(row.code) + '/' + action, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ revision: row.revision }) })
    if (current === generation) await readRows(current)
  })
}
watch([() => props.modId, productReadAccountEpoch], (_, __, cleanup) => {
  generation++; controller.abort(); controller = new AbortController()
  const active = controller
  cleanup(() => active.abort())
  config.value = undefined; selected.value = ''; rows.value = []; next.value = null; resetForm()
  filter.value = {}
  void run(async current => {
    const data = await request('')
    if (current !== generation) return
    config.value = data; selected.value = data.sections[0]?.id || ''; resetForm()
    if (selected.value) await readRows(current)
  })
}, { immediate: true, flush: 'sync' })
</script>
<style scoped>
.industry-workspace { padding: 20px; overflow: auto; min-width: 0; }
nav, form { display: flex; flex-wrap: wrap; gap: 12px; margin: 16px 0; align-items: end; }
label { display: grid; gap: 4px; }
button, input { padding: 8px; }
.records { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: 10px; border-bottom: 1px solid var(--xc-color-border); }
</style>
