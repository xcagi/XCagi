import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { useXcmaxSync } from '../../../admin-console/src/views/xcmaxAdmin/useXcmaxSync'
import { useXcmaxOverview } from '../../../admin-console/src/views/xcmaxAdmin/useXcmaxOverview'
import { useXcmaxAutonomyHealth } from '../../../admin-console/src/views/xcmaxAdmin/useXcmaxAutonomyHealth'
const mocks = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), alert: vi.fn(), health: vi.fn(), runtime: vi.fn(), closure: vi.fn() }))
vi.mock('@/utils/authenticatedEventStream', () => ({
  AuthenticatedEventStream: class { constructor(url) { return new EventSource(url) } },
}))
vi.mock('@/constants/personnelModApi', () => ({ getPersonnelModApiBase: () => '/api/personnel' }))
vi.mock('@/api', () => ({ api: { get: mocks.get, post: mocks.post } }))
vi.mock('@/api/xcmaxAdmin', () => ({ xcmaxAdminApi: { fetchAutonomyHealth: mocks.health } }))
vi.mock('@/api/xcmaxOps', () => ({ xcmaxOpsApi: { closureStatus: mocks.closure } }))
vi.mock('@/api/xcmaxMarketProxy', () => ({ default: { selfMaintenanceRuntimeStatus: mocks.runtime } }))
vi.mock('@/utils/appDialog', () => ({ appAlert: mocks.alert }))
const snapshot = {
  healthy: false,
  outbox_failed_count: 2,
  inbox_pending_count: 7,
  local_cursor: 22917,
  remote_cursor: 9013,
  outbox_count: 22917,
  conflict_count: 0,
  last_sync_at: '2026-08-03',
  last_received_at: '2026-08-05',
}
const eventSource = vi.fn(function () {
  this.close = vi.fn()
  this.addEventListener = (type, listener) => { this[`on${type}`] = listener }
})
beforeEach(() => {
  vi.resetAllMocks()
  vi.stubGlobal('EventSource', eventSource)
})
afterEach(() => {
  vi.unstubAllGlobals()
})
describe('admin status observations', () => {
  it.each([
    [false, {sent: 0, failed: 1, total_pending: 3}, '本批推送未完成：已确认 0 条，失败 1 条，未尝试 2 条'],
    [true, {sent: 1, failed: 1, total_pending: 2}, '本批推送未完成：已确认 1 条，失败 1 条，未尝试 0 条'],
    [true, {sent: 1, failed: 0, total_pending: 1}, '本批推送完成：已确认 1 条'],
    [true, {sent: 0, failed: 0, total_pending: 0}, '本批推送完成：已确认 0 条'],
    [true, {}, '推送失败: 同步推送回执未确认'],
    [true, {sent: 0, failed: 0, total_pending: 0, note: 'server-side noop'}, '推送失败: 同步推送回执未确认'],
  ])('reports the push receipt for this batch', async (success, data, expected) => {
    const recentErrors = ref([])
    const sync = useXcmaxSync({ recentErrors })
    mocks.post.mockResolvedValue({ success, data })
    await sync.triggerPush()
    expect(mocks.alert).toHaveBeenCalledWith(expected)
    expect(recentErrors.value).toHaveLength(expected.startsWith('本批推送完成') ? 0 : 1)
    expect(sync.syncing.value).toBe(false)
  })

  it.each([
    { success: false, message: 'upstream unavailable' },
    { success: true, data: { pull: { pulled: 0, error: 'internal peer detail' } } },
    { success: true, data: {} },
  ])('records an unconfirmed pull instead of displaying completion: %j', async (receipt) => {
    const recentErrors = ref([])
    const sync = useXcmaxSync({ recentErrors })
    mocks.post.mockResolvedValue(receipt)
    await sync.triggerPull()
    expect(recentErrors.value).toHaveLength(1)
    expect(mocks.alert).toHaveBeenCalledWith('拉取失败: 远端同步拉取未确认')
    expect(mocks.get).not.toHaveBeenCalled()
    expect(sync.syncing.value).toBe(false)
  })
  it.each([
    [false, { applied: 0, errors: 1 }, '已应用 0 条，冲突数待核对'],
    [false, { applied: 1, errors: 1, conflicts: 1 }, '已应用 1 条，冲突 1 条'],
    [false, null, '应用数待核对，冲突数待核对'],
    [true, { applied: 1, errors: 1, conflicts: 1 }, '已应用 1 条，冲突 1 条'],
  ])('records the confirmed pull and incomplete local application', async (success, apply, details) => {
    const recentErrors = ref([])
    const sync = useXcmaxSync({ recentErrors })
    mocks.post.mockResolvedValue({ success, data: { pull: { pulled: 2 }, apply } })
    mocks.get.mockResolvedValue({ success: true, data: snapshot })
    await sync.triggerPull()
    const message = `远端已获取 2 条，本地应用未完成（${details}）`
    expect(mocks.alert).toHaveBeenCalledWith(message)
    expect(recentErrors.value.map(item => item.message)).toEqual([message])
    expect(mocks.post).toHaveBeenCalledTimes(1)
    expect(sync.syncing.value).toBe(false)
  })

  it('reports a confirmed empty pull as completion', async () => {
    const recentErrors = ref([])
    const sync = useXcmaxSync({ recentErrors })
    mocks.post.mockResolvedValue({ success: true, data: { pull: { pulled: 0 }, apply: { applied: 0, errors: 0, conflicts: 0 } } })
    mocks.get.mockResolvedValue({ success: true, data: snapshot })
    await sync.triggerPull()
    expect(recentErrors.value).toHaveLength(0)
    expect(mocks.alert).toHaveBeenCalledWith('拉取完成：获取 0 条，应用 0 条，冲突 0 条')
  })
  it('does not fabricate initial zero counts and clears failed or unavailable snapshots', async () => {
    const { syncStatus, loadSyncStatus } = useXcmaxSync({ recentErrors: ref([]) })
    expect(syncStatus.value.state).toBe('unknown')
    expect(syncStatus.value.outboxCount).toBeUndefined()
    mocks.get.mockResolvedValueOnce({ success: true, data: snapshot })
    await loadSyncStatus()
    expect(syncStatus.value).toMatchObject({ outboxCount: 22917, outboxFailedCount: 2, inboxPendingCount: 7, lastReceivedAt: '2026-08-05' })
    mocks.get.mockRejectedValueOnce(new Error('offline'))
    const pending = loadSyncStatus()
    expect(syncStatus.value.state).toBe('loading')
    expect(syncStatus.value.lastReceivedAt).toBeUndefined()
    await pending
    expect(syncStatus.value.state).toBe('error')
    expect(syncStatus.value.localCursor).toBeUndefined()
    mocks.get.mockResolvedValueOnce({ success: true, data: { ...snapshot, note: 'uninitialized' } })
    await loadSyncStatus()
    expect(syncStatus.value.state).toBe('error')
    mocks.get.mockResolvedValueOnce({ success: true, data: { healthy: true, outbox_count: 0, conflict_count: 0 } })
    await loadSyncStatus()
    expect(syncStatus.value.outboxCount).toBe(0)
  })
  it('keeps newer SSE observations over a late HTTP failure and invalidates on disconnect', async () => {
    const sync = useXcmaxSync({ recentErrors: ref([]) })
    let reject
    mocks.get.mockReturnValue(new Promise((_, fail) => {
      reject = fail
    }))
    const pending = sync.loadSyncStatus()
    sync.startSyncStream()
    expect(eventSource).toHaveBeenCalledWith('/api/xcmax/sync/stream?view=status&since_cursor=0')
    const source = eventSource.mock.instances[0]
    const heartbeat = status => source.onmessage({ data: JSON.stringify({ type: 'heartbeat', status }) })
    heartbeat({ ...snapshot, note: 'uninitialized' })
    expect(sync.syncStatus.value).toMatchObject({ state: 'error', outboxCount: undefined })
    heartbeat(snapshot)
    reject(new Error('late'))
    await pending
    expect(sync.syncStatus.value.state).toBe('ready')
    source.onmessage({ data: JSON.stringify({ type: 'error', message: '同步数据暂时不可用' }) })
    expect(sync.syncStatus.value).toMatchObject({ state: 'error', outboxCount: undefined })
    heartbeat(snapshot)
    source.onerror()
    expect(sync.syncStatus.value.state).toBe('error')
    expect(sync.syncStatus.value.outboxCount).toBeUndefined()
    sync.stopSyncStream()
    heartbeat(snapshot)
    expect(sync.syncStatus.value.state).toBe('unknown')
  })
  it('keeps initial/loading/failed remote status distinct from observed offline', async () => {
    const overview = useXcmaxOverview()
    expect(overview.remoteStatus.value.reachable).toBeNull()
    let resolve
    mocks.get.mockReturnValue(new Promise(done => {
      resolve = done
    }))
    const pending = overview.loadRemoteStatus()
    await overview.loadRemoteStatus()
    expect(mocks.get).toHaveBeenCalledTimes(1)
    expect(overview.remoteStatus.value.state).toBe('loading')
    resolve({ data: { reachable: false } })
    await pending
    expect(overview.remoteStatus.value).toMatchObject({ state: 'ready', reachable: false })
    mocks.get.mockRejectedValueOnce(new Error('offline'))
    await overview.loadRemoteStatus()
    expect(overview.remoteStatus.value).toEqual({ state: 'error' })
    mocks.get.mockResolvedValueOnce({ status: 'healthy' })
    await overview.loadLocalStatus()
    expect(overview.localStatus.value.database).toBe('—')
  })
  it('distinguishes unavailable autonomy data from an observed false health check', async () => {
    const state = useXcmaxAutonomyHealth()
    expect(state.autonomyHealth.value.alive).toBeNull()
    mocks.health.mockRejectedValue(new Error('offline'))
    mocks.runtime.mockResolvedValue({})
    mocks.closure.mockResolvedValue({})
    await state.loadAutonomyHealth()
    expect(state.autonomyHealth.value.alive).toBeNull()
    expect(state.autonomyHealth.value.error).toBeTruthy()
    mocks.health.mockResolvedValue({ ok: false })
    await state.loadAutonomyHealth()
    expect(state.autonomyHealth.value.alive).toBe(false)
  })
})
