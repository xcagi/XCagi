import { apiFetch } from '@/utils/apiBase'

interface DeliveryReceipt {
  receipt_id: string; stage: string; version: string; host_sha?: string; package_sha256?: string; verified: boolean
}

export function usageReported(install: DeliveryReceipt, rows: DeliveryReceipt[] | undefined, stage: string) {
  const prefix = /^([a-f0-9]{64}):installed$/.exec(install.receipt_id)?.[1]
  return !!prefix && install.stage === 'installed' && /^[a-f0-9]{64}$/.test(install.package_sha256 || '') &&
    rows?.some(row => row.receipt_id === prefix + ':' + stage && row.stage === stage &&
      row.version === install.version && row.package_sha256 === install.package_sha256)
}

export interface ControlTask {
  id: string
  state: string
  reason: string
  request: { message: string; target: string; mode?: string; verify_on_windows?: boolean; ticket_id?: number; customer_id?: number; parent_task_id?: string; source_sha?: string; source_archive_sha256?: string }
  para_task_id: string
  updated_at: number
  execution: { status?: string; merge_commit_sha?: string; subtasks?: Array<{ id: string; device_name: string; status: string }>; reports?: Array<{ event_id: string; report: string; applied: number; status: string; received_at: string }> }
  delivery: { status: string }
  delivery_trace?: { observed_at: number | null; freshness: string; error?: string; source_commit?: string; source_archive_sha256?: string; runtime?: { git_sha?: string; release_id?: string; artifact_sha256?: string }; merge_commit_sha?: string; pull_request?: { number: number; url: string }; stages: Array<{ name: string; state: string; source: string; reference: string }> }
  facts?: { source: string; observed_at: number; tickets: Array<{ id: number; error?: string; title: string; status: string; resolution: { state?: string }; receipt_counts: { install_receipts: number; receipt_events: number }; delivery_verification?: { customer_acceptance: string; runtime_business_verified: boolean; completed: boolean; receipts: DeliveryReceipt[] } }> }
}
export interface Fleet {
  enabled: boolean
  freshness: string
  error: string
  observed_at: number | null
  primary_device_id: string
  devices: Array<{ id: string; name: string; status: string; last_seen: string; tools: Array<{ toolName: string; status: string; currentTask?: string }> }>
}
export interface ControlEvent {
  id: number
  state: string
  created_at: number
  attempt_id?: string
  detail?: Record<string, unknown>
}

async function json<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await apiFetch(path, options)
  const body = await response.json()
  if (!response.ok || body.success === false) throw new Error(body.detail || body.message || `HTTP ${response.status}`)
  return body as T
}

const base = '/api/xcmax/admin/mac-control'
export const readFleet = (signal?: AbortSignal) => json<Fleet>(`${base}/fleet`, { signal })
export const readTasks = (signal?: AbortSignal) => json<{ tasks: ControlTask[] }>(`${base}/tasks`, { signal })
export const readTask = (id: string, after = 0, signal?: AbortSignal, before?: number, eventLimit?: number) => json<{ task: ControlTask; cursor?: number; events: ControlEvent[]; has_previous?: boolean; has_more?: boolean }>(`${base}/tasks/${encodeURIComponent(id)}?${before === undefined ? `after=${after}` : `before=${before}`}${eventLimit === undefined ? '' : `&event_limit=${eventLimit}`}`, { signal })
export async function lookupControlRequest(requestKey: string): Promise<ControlTask | null> {
  const query = new URLSearchParams({ request_key: requestKey })
  const receipt = await json<{ success: boolean; request_key: string; task: ControlTask | null }>(`${base}/task-requests?${query}`, { method: 'GET', cache: 'no-store' })
  const task = receipt?.task
  if (receipt?.success !== true || receipt.request_key !== requestKey ||
      (task !== null && (!task || typeof task.id !== 'string' || !task.id.trim() || typeof task.state !== 'string' ||
        !task.request || !task.execution || !task.delivery))) {
    throw new Error('原任务受理回执无法核实')
  }
  return receipt.task
}
export const readCustomerFacts = (id: number) => json<{ source: string; observed_at: number; deliveries: unknown[] }>(`${base}/facts?customer_id=${id}`)
export const cancelTask = (id: string) => json(`${base}/tasks/${encodeURIComponent(id)}/cancel`, { method: 'POST' })
export const submitControlTask = (message: string, requestKey: string, target: string, mode: string, ticketId?: number, verifyOnWindows = false) => json<{ task: ControlTask }>(
  '/api/admin/codex-super-employee/messages', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message, durable_request: { request_key: requestKey, target, mode, ticket_id: ticketId, verify_on_windows: verifyOnWindows } }),
  },
)
