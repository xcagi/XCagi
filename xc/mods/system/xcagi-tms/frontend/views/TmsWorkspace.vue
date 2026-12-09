<script setup>
import { computed, onMounted, ref } from 'vue'
import { actions, availableActions, fields, formatTime, limits, request, states } from './waybill'

const { sdk } = defineProps({ sdk: { type: Object, required: true } })
const query = ref('')
const search = ref('')
const status = ref('')
const page = ref(1)
const perPage = 20
const rows = ref([])
const total = ref(0)
const canCreate = ref(false)
const canEdit = ref(false)
const listing = ref(false)
const listError = ref('')
const detail = ref(null)
const loadingDetail = ref(false)
const detailError = ref('')
const openId = ref(null)
const mode = ref('')
const draft = ref({})
const saving = ref(false)
const notice = ref('')
let listSequence = 0
let detailSequence = 0

const nextActions = computed(() => availableActions[detail.value?.status] || [])
const timeline = computed(() => [...(detail.value?.history || [])].sort((a, b) => b.version - a.version))
function allowed(action) {
  if (action === 'create') return canCreate.value
  return canEdit.value && nextActions.value.includes(action)
}
function closeDetail() {
  ++detailSequence
  openId.value = null
  detail.value = null
  loadingDetail.value = false
  detailError.value = ''
  mode.value = ''
  draft.value = {}
}
async function list() {
  const current = ++listSequence
  listing.value = true
  listError.value = ''
  const params = new URLSearchParams({ page: page.value, per_page: perPage })
  if (status.value) params.set('status', status.value)
  if (search.value) params.set('q', search.value)
  try {
    const data = await request(sdk, '/waybills?' + params)
    if (current !== listSequence || sdk.signal.aborted) return
    rows.value = data.data
    total.value = data.total
    canCreate.value = data.can_create === true
    canEdit.value = data.can_edit === true
    if (mode.value && !allowed(mode.value)) {
      mode.value = ''
      draft.value = {}
    }
    if (!rows.value.length && page.value > 1 && page.value > Math.ceil(total.value / perPage)) {
      page.value = Math.max(1, Math.ceil(total.value / perPage))
      await list()
    }
  } catch (error) {
    if (current !== listSequence || sdk.signal.aborted) return
    rows.value = []; total.value = 0; canCreate.value = false; canEdit.value = false
    closeDetail()
    listError.value = error.status ? error.message : '运单列表读取失败，请刷新重试。'
  } finally {
    if (current === listSequence) listing.value = false
  }
}
function filter() {
  if (saving.value || mode.value) return
  closeDetail()
  notice.value = ''
  search.value = query.value.trim()
  page.value = 1
  list()
}
function move(by) {
  closeDetail()
  page.value += by
  list()
}
async function open(id) {
  closeDetail()
  const current = detailSequence
  openId.value = id
  loadingDetail.value = true
  try {
    const data = await request(sdk, '/waybills/' + encodeURIComponent(id))
    if (current === detailSequence && !sdk.signal.aborted) detail.value = data
  } catch (error) {
    if (current === detailSequence && !sdk.signal.aborted) detailError.value = error.status ? error.message : '运单详情读取失败，请重试。'
  } finally {
    if (current === detailSequence) loadingDetail.value = false
  }
}
function edit(action) {
  if (saving.value || listing.value || !allowed(action)) return
  if (action === 'create') closeDetail()
  mode.value = action
  draft.value = {}
  detailError.value = ''; notice.value = ''
}
async function submit() {
  if (saving.value || !allowed(mode.value)) return
  const action = mode.value
  const id = openId.value
  const creating = action === 'create'
  const payload = creating ? {} : {action, expected_version: detail.value.version}
  for (const [key, label] of fields[action]) {
    const value = (draft.value[key] || '').trim()
    if (!value && key !== 'source_ref') {
      detailError.value = '请填写' + label + '。'
      return
    }
    if (value) payload[key] = value
  }
  saving.value = true
  detailError.value = ''
  try {
    const record = await request(sdk, creating ? '/waybills' : '/waybills/' + encodeURIComponent(id) + '/actions', payload)
    if (sdk.signal.aborted) return
    detail.value = record
    openId.value = record.id
    mode.value = ''
    notice.value = '已保存 · ' + record.waybill_no + ' · ' + states[record.status]
    await list()
  } catch (error) {
    if (sdk.signal.aborted) return
    if ([401, 403].includes(error.status)) {
      closeDetail()
      await list()
      notice.value = error.message
    } else if (error.status === 409 && !creating) {
      await open(id)
      notice.value = error.message
    } else {
      detailError.value = error.status ? error.message : '提交回执未收到。可使用相同内容重试，或重新读取运单核对结果。'
    }
  } finally {
    saving.value = false
  }
}
async function refresh() {
  notice.value = ''
  const id = openId.value
  await list()
  if (!listError.value && id !== null && id === openId.value && !mode.value) await open(id)
}
onMounted(list)
</script>

<template>
  <main class="tms-workspace">
    <header class="tms-heading"><h1>TMS 运输管理</h1>
      <div class="tms-tools">
        <button :disabled="listing || saving || !!mode" @click="refresh">刷新</button>
        <button v-if="canCreate" class="primary" :disabled="listing || saving || !!mode" @click="edit('create')">登记运单</button>
      </div>
    </header>
    <form class="tms-search" @submit.prevent="filter">
      <label>运单搜索<input v-model="query" type="search" maxlength="200" :disabled="saving || !!mode" placeholder="输入关键字"></label>
      <label>运输状态<select v-model="status" :disabled="saving || !!mode" @change="filter">
        <option value="">全部状态</option><option v-for="(label, key) in states" :key="key" :value="key">{{ label }}</option>
      </select></label>
      <button :disabled="saving || !!mode">查询</button>
    </form>
    <p v-if="notice" role="status" class="notice">{{ notice }}</p>
    <section v-if="mode || detail || loadingDetail || detailError" class="tms-panel">
      <header v-if="mode === 'create'"><h2>登记运单</h2></header>
      <p v-if="loadingDetail" role="status">正在读取运单详情…</p>
      <header v-if="detail"><h2>{{ detail.waybill_no }}</h2><span class="state" :data-state="detail.status">{{ states[detail.status] }}</span></header>
      <dl v-if="detail" class="facts">
        <div><dt>起运地</dt><dd>{{ detail.origin }}</dd></div><div><dt>目的地</dt><dd>{{ detail.destination }}</dd></div>
        <div><dt>托运货物</dt><dd>{{ detail.cargo }}</dd></div>
        <div v-if="detail.source_ref"><dt>来源单号</dt><dd>{{ detail.source_ref }}</dd></div>
        <div v-if="detail.carrier"><dt>承运商</dt><dd>{{ detail.carrier }}</dd></div>
        <div v-if="detail.vehicle"><dt>车辆</dt><dd>{{ detail.vehicle }}</dd></div>
        <div v-if="detail.recipient"><dt>签收人</dt><dd>{{ detail.recipient }}</dd></div>
        <div v-if="detail.proof_ref"><dt>签收凭证编号</dt><dd>{{ detail.proof_ref }}</dd></div>
      </dl>
      <div v-if="detail && !mode && canEdit" class="tms-tools">
        <button v-for="action in nextActions" :key="action" :disabled="saving || listing" @click="edit(action)">{{ actions[action] }}</button>
      </div>
      <form v-if="allowed(mode)" class="tms-edit" @submit.prevent="submit">
        <h3 v-if="mode !== 'create'">{{ actions[mode] }}</h3>
        <div class="tms-fields">
          <label v-for="[key, label] in fields[mode]" :key="key">{{ label }}
            <textarea v-if="key === 'note'" v-model.trim="draft[key]" :name="key" :maxlength="limits[key]" required :disabled="saving" rows="2"></textarea>
            <input v-else v-model.trim="draft[key]" :name="key" :maxlength="limits[key]" :required="key !== 'source_ref'" :disabled="saving">
          </label>
        </div>
        <div class="tms-tools">
          <button class="primary" :disabled="saving">{{ saving ? '正在提交…' : '提交' }}</button>
          <button type="button" :disabled="saving" @click="mode = ''; detailError = ''">取消</button>
        </div>
      </form>
      <p v-if="detailError" role="alert" class="error">{{ detailError }}
        <button v-if="openId !== null && !mode" @click="open(openId)">重读详情</button>
      </p>
      <div v-if="detail" class="tms-history"><h3>运输记录</h3>
        <ol><li v-for="event in timeline" :key="event.version">
          <strong>{{ actions[event.action] || states[event.status] }}</strong>
          <span>{{ event.actor_name }} · {{ formatTime(event.at) }}</span>
          <p v-if="event.note">{{ event.note }}</p>
        </li></ol>
      </div>
      <button v-if="openId !== null && !mode" :disabled="saving" @click="closeDetail">收起详情</button>
    </section>
    <section class="tms-panel" aria-labelledby="tms-list"><header><h2 id="tms-list">运单台账</h2><span v-if="!listing && !listError">共 {{ total }} 票</span></header>
      <p v-if="listing" role="status">正在读取运单…</p>
      <p v-else-if="listError" role="alert" class="error">{{ listError }} <button @click="list">重试</button></p>
      <div v-else-if="rows.length" class="tms-scroll"><table>
        <thead><tr><th>运单号</th><th>起运地</th><th>目的地</th><th>货物</th><th>承运商</th><th>状态</th></tr></thead>
        <tbody><tr v-for="row in rows" :key="row.id" :class="{ selected: row.id === openId }">
          <td><button class="tms-link" :disabled="saving || !!mode" @click="open(row.id)">{{ row.waybill_no }}</button></td>
          <td>{{ row.origin }}</td><td>{{ row.destination }}</td><td>{{ row.cargo }}</td><td>{{ row.carrier || '—' }}</td>
          <td><span class="state" :data-state="row.status">{{ states[row.status] }}</span></td>
        </tr></tbody>
      </table></div>
      <p v-else>{{ search || status ? '没有符合条件的运单。' : '暂无运单。' }}</p>
      <footer v-if="total > perPage">第 {{ page }} / {{ Math.ceil(total / perPage) }} 页
        <button :disabled="page === 1 || listing || saving || !!mode" @click="move(-1)">上一页</button>
        <button :disabled="page * perPage >= total || listing || saving || !!mode" @click="move(1)">下一页</button>
      </footer>
    </section>
  </main>
</template>
