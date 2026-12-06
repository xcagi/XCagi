<template>
  <section class="workbook-authorization" aria-label="所有者工作表导出授权">
    <div class="workbook-authorization__head">
      <strong>本次工作表导出</strong>
      <button type="button" @click="dismiss">关闭</button>
    </div>
    <p v-if="selection.reason">{{ selection.reason }}</p>
    <template v-else>
      <p>导出当前聊天中所选工作表的预览行。请核对将写入新文件的数据。</p>
      <details v-for="book in selection.workbooks" :key="book.name">
        <summary>{{ book.name }} · {{ book.rows.length }} 行</summary>
        <div class="workbook-authorization__data"><table>
          <thead><tr><th v-for="column in columns(book)" :key="column" scope="col">{{ column }}</th></tr></thead>
          <tbody><tr v-for="(row, index) in book.rows" :key="index">
            <td v-for="column in columns(book)" :key="column">{{ row[column] }}</td>
          </tr></tbody>
        </table></div>
      </details>
      <button v-if="!preview" type="button" :disabled="busy" @click="prepare">预览导出授权</button>
    </template>
    <template v-if="preview">
      <p>允许当前会话执行 {{ preview.steps.length }} 次工作表导出，费用上限 {{ preview.max_cost_units }} 单位。授权于 {{ new Date(preview.expires_at * 1000).toLocaleString() }} 到期。</p>
      <ul><li v-for="step in preview.steps" :key="step.params.file_path">{{ step.params.file_path }} · {{ step.params.rows.length }} 行</li></ul>
      <button v-if="!submitted" type="button" :disabled="busy || revoking || expired" @click="confirm">以所有者身份授权并执行</button>
      <button type="button" :disabled="revoking" @click="revoke">撤销本次授权</button>
      <span v-if="expired" role="status">授权已到期</span>
    </template>
    <p v-if="runId" role="status">
      已创建任务 {{ runId }}。
      <RouterLink :to="{ name: 'task-workspace', params: { taskId: runId }, query: { conversation: conversationId } }" target="_blank" rel="noopener">查看原任务、导出文件和核验回执</RouterLink>
    </p>
    <p v-if="message" role="status">{{ message }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { agentRunsApi, type OwnerWorkbook, type OwnerWorkbookPreview } from '@/api/agentRuns'
import { captureAuthSession } from '@/utils/authSessionCache'
import type { WorkbookSelection } from '@/composables/ownerWorkbookSelection'

const props = defineProps<{ selection: WorkbookSelection; conversationId: string; scopeKey: string }>()
const emit = defineEmits<{ close: []; created: [runId: string] }>()
const sessionIsCurrent = captureAuthSession()
const preview = shallowRef<OwnerWorkbookPreview | null>(null)
const busy = ref(false), revoking = ref(false), submitted = ref(false)
const runId = ref(''), message = ref(''), now = ref(Date.now())
const expired = computed(() => !!preview.value && now.value >= preview.value.expires_at * 1000)
let revision = 0, timer: ReturnType<typeof setInterval> | undefined
const columns = (book: OwnerWorkbook) => [...new Set(book.rows.flatMap(row => Object.keys(row)))]

async function release(scopeId: string) {
  const result = await agentRunsApi.revokeOwnerWorkbooks(scopeId)
  if (!result.success || result.data?.scope_id !== scopeId || result.data?.state !== 'revoked') {
    throw new Error('没有收到服务端撤销回执。')
  }
}
function retire() {
  revision++
  const scopeId = preview.value?.scope_id
  preview.value = null
  busy.value = false
  revoking.value = false
  submitted.value = false
  runId.value = ''
  message.value = ''
  if (scopeId) void release(scopeId).catch(() => undefined)
}
watch(() => [props.conversationId, props.scopeKey, props.selection], retire, { deep: true, flush: 'sync' })
onMounted(() => {
  timer = setInterval(() => { now.value = Date.now() }, 1000)
  window.addEventListener('pagehide', retire)
})
onBeforeUnmount(() => {
  clearInterval(timer)
  window.removeEventListener('pagehide', retire)
  retire()
})

async function prepare() {
  if (!sessionIsCurrent() || busy.value || preview.value || props.selection.reason || !props.selection.workbooks.length) return
  const generation = ++revision
  runId.value = ''
  const books = props.selection.workbooks
  busy.value = true
  message.value = ''
  try {
    const result = await agentRunsApi.previewOwnerWorkbooks(props.conversationId, books)
    const grant = result.data
    if (generation !== revision || !sessionIsCurrent()) {
      if (grant?.scope_id) void release(grant.scope_id).catch(() => undefined)
      return
    }
    const matches = result.success && grant?.scope_id && grant.preview && Number.isFinite(grant.expires_at)
      && grant.expires_at * 1000 > Date.now() && Number.isFinite(grant.max_cost_units) && grant.max_cost_units >= 0
      && Array.isArray(grant.steps) && grant.steps.length === books.length && grant.steps.every((step, i) => {
        const rows = step?.params?.rows, expected = books[i].rows
        return step?.tool_id === 'excel_analysis' && step.action === 'export' && step.params?.file_path === `${books[i].name.trim()}.xlsx`
          && Array.isArray(rows) && rows.length === expected.length && rows.every((row, j) =>
            row && Object.keys(row).length === Object.keys(expected[j]).length
            && Object.entries(expected[j]).every(([key, value]) => Object.hasOwn(row, key) && row[key] === value))
      })
    if (!grant || !matches) {
      if (grant?.scope_id) void release(grant.scope_id).catch(() => undefined)
      throw new Error(result.message || '服务端授权范围与所选工作表不符，请重新核对。')
    }
    preview.value = grant
  } catch (error) {
    if (generation === revision) message.value = error instanceof Error ? error.message : '读取授权预览失败。'
  } finally { if (generation === revision) busy.value = false }
}
async function confirm() {
  const grant = preview.value
  if (!sessionIsCurrent() || !grant || busy.value || submitted.value || revoking.value || Date.now() >= grant.expires_at * 1000) return
  const generation = revision
  busy.value = true
  submitted.value = true
  message.value = ''
  try {
    const result = await agentRunsApi.confirmOwnerWorkbooks(props.conversationId, grant.preview)
    if (generation !== revision || !sessionIsCurrent()) return
    if (!result.success || !result.data?.run_id) throw new Error(result.message || '缺少原任务回执。')
    runId.value = result.data.run_id
    emit('created', runId.value)
  } catch (error) {
    if (generation === revision) message.value = `${error instanceof Error ? error.message : '提交结果未知。'} 请在任务中心核对本次提交。`
  } finally { if (generation === revision) busy.value = false }
}
async function revoke() {
  const grant = preview.value
  if (!grant || revoking.value) return false
  const generation = ++revision
  busy.value = false
  revoking.value = true
  try {
    await release(grant.scope_id)
    if (generation !== revision) return false
    preview.value = null
    submitted.value = false
    message.value = '服务端已撤销本次授权。'
    return true
  } catch {
    if (generation === revision) message.value = '撤销未获确认，请重试并在任务中心核对执行状态。'
    return false
  } finally { if (generation === revision) revoking.value = false }
}
async function dismiss() {
  if (!preview.value) {
    retire()
    emit('close')
  } else if (await revoke()) emit('close')
}
</script>

<style scoped>
.workbook-authorization { padding: .7rem; border: 1px solid var(--app-border); border-radius: .5rem; }
.workbook-authorization__head { display: flex; align-items: center; justify-content: space-between; gap: .75rem; }
.workbook-authorization__data { overflow: auto; max-height: 12rem; }
.workbook-authorization th, .workbook-authorization td { padding: .2rem .5rem; text-align: start; }
.workbook-authorization button { margin-inline-end: .4rem; }
</style>
