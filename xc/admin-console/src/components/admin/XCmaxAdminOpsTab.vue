<template>
  <div class="xcmax-admin-ops">
    <div class="ops-toolbar">
      <router-link class="btn btn-primary btn-sm" :to="{ name: 'duty-roster-graph', query: { view: 'department' } }">打开日更全链路编制图</router-link>
      <button class="btn btn-secondary btn-sm" type="button" :disabled="loading || staffingBusy" @click="refresh">
        <i class="fa fa-refresh" :class="{ 'fa-spin': loading }" aria-hidden="true"></i>
        {{ loading ? '刷新中…' : '刷新编制/任务' }}
      </button>
    </div>

    <div v-if="errorMessage" class="ops-error">{{ errorMessage }}</div>

    <AdminSectionNav v-model="section" label="工作分区" :items="[{ value: 'health', label: '编制与健康' }, { value: 'dispatch', label: '调度下发' }, { value: 'jobs', label: '编排任务' }]" />
    <div class="admin-pane" tabindex="0" aria-label="工作内容">
    <div v-show="section === 'health'" class="admin-card">
      <div class="card-header">
        <h3>编制与健康</h3>
        <div class="health-statuses">
          <span class="status-badge" :class="staffingReady ? 'badge-ok' : 'badge-warn'">
            {{ staffingReady ? '编制就绪' : roster?.catalogVerified ? '编制待补齐' : '编制待核实' }}
          </span>
          <span class="status-badge" :class="staffingReady && roster?.deliverable ? 'badge-ok' : 'badge-warn'">
            {{ staffingReady && roster?.deliverable ? '交付就绪' : roster?.deliveryVerified ? '交付待处理' : '交付待核实' }}
          </span>
        </div>
      </div>
      <dl class="card-info">
        <dt>计划编制</dt>
        <dd>{{ roster?.rows.length ?? '待核实' }}</dd>
        <dt>已注册</dt>
        <dd>{{ roster?.catalogVerified ? roster.rows.length - catalogGap.length : '待核实' }}</dd>
        <dt>本地已装</dt>
        <dd>{{ roster?.rows.filter(row => row.local_installed).length ?? '待核实' }}</dd>
        <dt>编制缺口</dt>
        <dd>{{ roster?.catalogVerified ? catalogGap.length : '待核实' }}</dd>
      </dl>
      <p v-if="roster && !(staffingReady && roster.deliverable)" class="empty-hint">
        {{ roster.blockers.length ? '交付阻塞原因：' : '交付状态尚未确认具体原因，请刷新核实。' }}
      </p>
      <ul v-if="roster?.blockers.length" class="ops-missing-list">
        <li v-for="(blocker, index) in roster.blockers" :key="index">{{ blockerLabel(blocker.code) }} · {{ blocker.count }} 项</li>
      </ul>
      <ul v-if="catalogGap.length" class="ops-missing-list">
        <li v-for="id in catalogGap" :key="id">{{ id }}</li>
      </ul>
      <div class="staffing-actions">
        <button type="button" class="btn btn-secondary btn-sm" :disabled="loading || staffingBusy || !missingCatalog.length" @click="updateStaffing('onboard')">登记目录缺岗</button>
        <button type="button" class="btn btn-secondary btn-sm" :disabled="loading || staffingBusy || !installTarget" @click="updateStaffing('install')">安装首个本地缺包{{ installTarget ? ' · ' + installTarget : '' }}</button>
      </div>
    </div>

    <div v-show="section === 'dispatch'" class="admin-card">
      <div class="card-header">
        <h3>调度下发</h3>
      </div>
      <label class="ops-label">任务描述</label>
      <textarea
        v-model="dispatchText"
        class="ops-textarea"
        rows="3"
        placeholder="输入需要调度的任务"
      />
      <div class="card-actions">
        <button
          class="btn btn-primary btn-sm"
          type="button"
          :disabled="dispatching || !dispatchText.trim()"
          @click="submitDispatch"
        >
          {{ dispatching ? '下发中…' : '下发任务' }}
        </button>
      </div>
      <pre v-if="dispatchResult" class="ops-json">{{ dispatchResult }}</pre>
    </div>

    <div v-show="section === 'jobs'" class="admin-card admin-card--wide">
      <div class="card-header">
        <h3>编排任务</h3>
        <span class="status-badge badge-info">{{ jobs.length }} 条</span>
      </div>
      <table v-if="jobs.length" class="module-table">
        <thead>
          <tr>
            <th>ID</th>
            <th>状态</th>
            <th>摘要</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="job in jobs" :key="job.id">
            <td class="mono small">{{ job.id }}</td>
            <td>{{ job.status || '—' }}</td>
            <td class="small">{{ job.summary || '—' }}</td>
          </tr>
        </tbody>
      </table>
      <p v-else class="empty-hint">暂无任务，可先下发调度或点击刷新。</p>
    </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import AdminSectionNav from './AdminSectionNav.vue'
import { xcmaxOpsApi } from '@/api/xcmaxOps'
import { appAlert } from '@/utils/appDialog'

const section = ref('health')
const loading = ref(false)
const staffingBusy = ref(false)
const dispatching = ref(false)
const errorMessage = ref('')
const dispatchText = ref('日更编排检查')
const dispatchResult = ref('')

type RosterRow = { id: string; in_catalog: boolean | null; local_installed: boolean }
type DeliveryBlocker = { code: string; count: number }
const roster = ref<{ rows: RosterRow[]; catalogVerified: boolean; verified: boolean; deliveryVerified: boolean; deliverable: boolean; blockers: DeliveryBlocker[] } | null>(null)
const staffingReady = computed(() => Boolean(roster.value?.catalogVerified
  && roster.value.rows.length > 0
  && roster.value.rows.every(row => row.in_catalog === true && row.local_installed)))

function blockerLabel(code: string) {
  const labels: Record<string, string> = {
    REMOTE_STAFFING_UNVERIFIED: '远端编制未核实',
    CHANGE_REQUESTS_UNVERIFIED: '变更审批状态未核实',
    REMOTE_STAFFING_GAP: '目录编制缺岗',
    LOCAL_EMPLOYEE_PACK_MISSING: '本地员工包缺失',
    PENDING_CHANGE_REQUESTS: '待审变更申请',
  }
  return Object.prototype.hasOwnProperty.call(labels, code) ? labels[code] : '其他交付阻塞'
}

function isDeliveryBlocker(raw: unknown): raw is DeliveryBlocker {
  if (!raw || typeof raw !== 'object') return false
  const blocker = raw as Partial<DeliveryBlocker>
  return typeof blocker.code === 'string' && blocker.code.length > 0
    && typeof blocker.count === 'number' && Number.isSafeInteger(blocker.count) && blocker.count > 0
}
const catalogGap = computed(() => roster.value?.catalogVerified
  ? roster.value.rows.filter(row => row.in_catalog === false).map(row => row.id) : [])
// Keep the stricter write guard independent of read-only catalog evidence.
const missingCatalog = computed(() => roster.value?.verified ? catalogGap.value : [])
const missingLocal = computed(() => roster.value?.verified
  ? roster.value.rows.filter(row => row.in_catalog === true && !row.local_installed).map(row => row.id) : [])
const installTarget = computed(() => missingLocal.value[0])

type JobRow = { id: string; status?: string; summary?: string }
const jobs = ref<JobRow[]>([])

function isRosterRow(raw: unknown): raw is RosterRow {
  if (!raw || typeof raw !== 'object') return false
  const row = raw as Partial<RosterRow>
  return typeof row.id === 'string' && row.id.length > 0 && row.id.trim() === row.id
    && (typeof row.in_catalog === 'boolean' || row.in_catalog === null)
    && typeof row.local_installed === 'boolean'
}

async function readRoster() {
  roster.value = null
  const reply = await xcmaxOpsApi.closureStatus() as Record<string, unknown> | null
  const data = (reply?.data ?? reply) as Record<string, unknown> | null
  const rows = data?.roster_rows
  if (reply?.success === false || !Array.isArray(rows) || !rows.every(isRosterRow)
    || new Set(rows.map(row => row.id)).size !== rows.length) {
    throw new Error('编制状态暂时无法核实')
  }
  const catalogVerified = rows.length > 0 && rows.every(row => row.in_catalog !== null)
    && (data?.catalog_verified === true || (data?.catalog_verified === undefined && data?.remote_verified === true))
  const verified = catalogVerified && data?.remote_verified === true && data?.change_requests_verified !== false
  const rawBlockers = data?.blockers
  const blockers = Array.isArray(rawBlockers) ? rawBlockers.filter(isDeliveryBlocker) : []
  const deliveryVerified = verified && Array.isArray(rawBlockers) && rawBlockers.every(isDeliveryBlocker)
    && typeof data?.deliverable === 'boolean'
  roster.value = { rows, catalogVerified, verified, deliveryVerified,
    deliverable: deliveryVerified && data?.deliverable === true && blockers.length === 0, blockers }
}

async function updateStaffing(action: 'onboard' | 'install') {
  if (staffingBusy.value || loading.value) return
  const selectedMissing = new Set(missingCatalog.value)
  const selectedInstall = installTarget.value
  staffingBusy.value = true
  errorMessage.value = ''
  try {
    await readRoster()
    if (action === 'onboard') {
      const employeeIds = missingCatalog.value.filter(id => selectedMissing.has(id))
      if (!employeeIds.length) return
      const result = await xcmaxOpsApi.staffingOnboard({ employee_ids: employeeIds, dry_run: false })
      await appAlert(JSON.stringify(result, null, 2))
    } else {
      if (!selectedInstall || !missingLocal.value.includes(selectedInstall)) return
      const result = await xcmaxOpsApi.staffingInstallLocal({ employee_id: selectedInstall })
      await appAlert(JSON.stringify(result, null, 2))
    }
    await readRoster()
  } catch (cause) {
    roster.value = null
    errorMessage.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    staffingBusy.value = false
  }
}

async function refresh() {
  if (loading.value || staffingBusy.value) return
  loading.value = true
  errorMessage.value = ''
  try {
    await readRoster()
  } catch (cause) {
    errorMessage.value = cause instanceof Error ? cause.message : String(cause)
  }
  try {
    const jobRes = await xcmaxOpsApi.listJobs(30)
    const rows =
      (jobRes as { data?: unknown })?.data ??
      (jobRes as { jobs?: unknown })?.jobs ??
      jobRes
    const list = Array.isArray(rows) ? rows : []
    jobs.value = list.map((row, i) => {
      const r = row && typeof row === 'object' ? (row as Record<string, unknown>) : {}
      return {
        id: String(r.id ?? r.job_id ?? i),
        status: String(r.status ?? r.state ?? ''),
        summary: String(r.task_description ?? r.summary ?? r.message ?? ''),
      }
    })
  } catch (e) {
    errorMessage.value = e instanceof Error ? e.message : String(e)
  } finally {
    loading.value = false
  }
}

async function submitDispatch() {
  dispatching.value = true
  dispatchResult.value = ''
  try {
    const res = await xcmaxOpsApi.dispatch({ task_description: dispatchText.value.trim() })
    dispatchResult.value = JSON.stringify(res, null, 2)
    await refresh()
  } catch (e) {
    await appAlert(e instanceof Error ? e.message : String(e))
  } finally {
    dispatching.value = false
  }
}

onMounted(() => {
  void refresh()
})
</script>

<style scoped>
.xcmax-admin-ops {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.ops-toolbar {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.staffing-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.ops-error {
  color: var(--admin-danger-text);
  font-size: 13px;
}

.ops-label {
  display: block;
  font-size: 12px;
  color: var(--admin-muted);
  margin-bottom: 6px;
}

.ops-textarea {
  width: 100%;
  font-family: inherit;
  font-size: 13px;
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid rgba(15, 23, 42, 0.15);
  resize: vertical;
}

.ops-json {
  margin-top: 10px;
  padding: 10px;
  font-size: 11px;
  background: var(--admin-code-bg);
  color: var(--admin-code-text);
  border-radius: 6px;
  overflow: auto;
  max-height: 200px;
}

.ops-missing-list {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--admin-muted);
}

.admin-card {
  padding: 16px 18px;
}

.admin-card--wide {
  grid-column: 1 / -1;
}

.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.health-statuses {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 6px;
}

.card-header h3 {
  margin: 0;
  font-size: 15px;
}

.card-info {
  display: grid;
  grid-template-columns: 100px 1fr;
  gap: 6px 12px;
  font-size: 13px;
}

.card-actions {
  margin-top: 10px;
}

.module-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.module-table th,
.module-table td {
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
  padding: 8px 6px;
  text-align: left;
}

.mono {
  font-family: ui-monospace, monospace;
}

.small {
  font-size: 11px;
}

.empty-hint {
  color: var(--admin-muted);
  font-size: 13px;
}

.status-badge {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
}

.badge-ok {
  background: var(--admin-success-bg);
  color: var(--admin-success-text);
}

.badge-warn {
  background: var(--admin-warning-bg);
  color: var(--admin-warning-text);
}

.badge-info {
  background: #e0f2fe;
  color: #0369a1;
}
</style>
