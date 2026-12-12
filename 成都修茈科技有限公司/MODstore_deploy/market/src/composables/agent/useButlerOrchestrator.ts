import { useRoute, useRouter } from 'vue-router'
import { useAgentStore } from '../../stores/agent'
import { useAuthStore } from '../../stores/auth'
import { ApiError } from '../../infrastructure/http/client'
import { api } from '../../api'
import type { OrchestrationSession } from '../../types/agent'

const POLL_INTERVAL_MS = 1200
const FOREGROUND_MS = 120_000

async function waitForReceipt<T>(ms: number, send: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const controller = new AbortController()
  let timer!: ReturnType<typeof setTimeout>
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      reject(new Error('等待回执超时'))
      controller.abort()
    }, ms)
  })
  try {
    return await Promise.race([send(controller.signal), timeout])
  } finally {
    clearTimeout(timer)
  }
}

export type OrchestrationTarget = {
  type: 'mod' | 'workflow' | 'employee'
  id: string
}

export function useButlerOrchestrator() {
  const route = useRoute()
  const router = useRouter()
  const agentStore = useAgentStore()
  const auth = useAuthStore()

  /** 根据当前路由推断可编辑的目标（Mod / 工作流 / 员工）。*/
  function detectTarget(): OrchestrationTarget | null {
    if (route.name === 'mod-authoring') {
      const modId = route.params.modId
      if (typeof modId === 'string' && modId) {
        return { type: 'mod', id: modId }
      }
    }
    if (route.name === 'workbench-shell') {
      const target = route.params.target
      const id = route.params.id
      if (target === 'workflow' && typeof id === 'string' && id) {
        return { type: 'workflow', id }
      }
      if (target === 'employee' && typeof id === 'string' && id) {
        return { type: 'employee', id }
      }
    }
    return null
  }

  /**
   * 启动编排管线：POST /api/agent/butler/orchestrate → 轮询 /api/workbench/sessions/{id}
   * 调用前确保已拿到用户确认（requestAction high-risk）。
   */
  async function start(brief: string, scope?: string): Promise<{ ok: boolean; error?: string; sessionId?: string; unconfirmed?: boolean }> {
    const generation = agentStore.conversationGeneration
    const owner = auth.user?.id
    const isCurrent = () => generation === agentStore.conversationGeneration && owner === auth.user?.id
    const tgt = detectTarget()
    if (!tgt) {
      return {
        ok: false,
        error: '当前页面无法直接改写，请先打开具体的 Mod / 工作流 / 员工页',
      }
    }

    agentStore.setMode('orchestrating')

    let sessionId: string
    try {
      const resp = (await waitForReceipt(30_000, (signal) => api.butlerOrchestrateStart({
        target_type: tgt.type,
        target_id: tgt.id,
        brief,
        scope: scope || 'auto',
      }, signal))) as { session_id: string; status: string }
      if (typeof resp?.session_id !== 'string' || !resp.session_id.trim()) throw new Error('缺少任务编号')
      sessionId = resp.session_id
    } catch (failure) {
      if (!isCurrent()) return { ok: false, error: '原会话已停止或变化，已发出的改写请求结果尚未确认。' }
      agentStore.setMode('error')
      if (failure instanceof ApiError && [400, 401, 403, 404, 409, 422, 429].includes(failure.status)) {
        return { ok: false, error: failure.message }
      }
      return { ok: false, unconfirmed: true, error: '未取得改写回执，请先核对原任务，勿重复提交。' }
    }
    if (!isCurrent()) {
      // Keep the receipt with the original caller; never publish it in the new account.
      return { ok: false, sessionId, error: '原会话已停止或变化，已发出的改写请求结果尚未确认。' }
    }

    // Seed the store so the overlay appears immediately
    agentStore.orchestrationSession = {
      sessionId,
      steps: [],
      status: 'running',
    }

    // Fire-and-forget poll loop; overlay reacts to store changes
    void _pollLoop(sessionId, isCurrent)
    return { ok: true }
  }

  async function _pollLoop(sid: string, isCurrent: () => boolean): Promise<void> {
    const ownsSession = () => isCurrent() && agentStore.orchestrationSession?.sessionId === sid
    const until = Date.now() + FOREGROUND_MS
    let failures = 0
    while (ownsSession() && Date.now() < until) {
      try {
        const s = (await waitForReceipt(Math.min(12_000, until - Date.now()), (signal) =>
          api.workbenchGetSession(sid, signal),
        )) as {
          id: string
          user_id: number
          status: string
          steps: OrchestrationSession['steps']
          error?: string | null
          artifact?: Record<string, unknown> | null
        }
        if (!ownsSession()) return
        if (s.id !== sid || s.user_id !== auth.user?.id || !['running', 'done', 'error'].includes(s.status) || !Array.isArray(s.steps)) {
          throw new Error('无法核对改写回执')
        }
        const prev = agentStore.orchestrationSession
        const mergedSteps = _mergeStepsMonotonic(prev?.steps, s.steps ?? [])
        agentStore.orchestrationSession = {
          sessionId: sid,
          steps: mergedSteps,
          status: (s.status === 'done' || s.status === 'error' ? s.status : 'running') as OrchestrationSession['status'],
          error: s.error ?? null,
          artifact: s.artifact ?? null,
        }
        failures = 0
        if (s.status === 'done' || s.status === 'error') {
          if (s.status === 'done') {
            agentStore.setMode('idle')
          } else {
            agentStore.setMode('error')
          }
          return
        }
      } catch {
        if (!ownsSession()) return
        if (++failures >= 3) break
      }
      await _delay(Math.min(POLL_INTERVAL_MS, Math.max(0, until - Date.now())))
    }
    if (!ownsSession()) return
    agentStore.orchestrationSession = {
      sessionId: sid,
      steps: agentStore.orchestrationSession?.steps ?? [],
      status: 'unconfirmed',
      error: '暂时无法确认改写结果，后台任务可能仍在进行。请核对原任务，勿重复提交。',
    }
    agentStore.setMode('idle')
  }

  function recheck() {
    const session = agentStore.orchestrationSession
    if (session?.status !== 'unconfirmed') return
    const generation = agentStore.conversationGeneration
    const owner = auth.user?.id
    session.status = 'running'
    session.error = null
    agentStore.setMode('orchestrating')
    void _pollLoop(session.sessionId, () => generation === agentStore.conversationGeneration && owner === auth.user?.id)
  }

  /** 完成后全页刷新（最简单：重新加载当前路由数据）。*/
  function refreshAfterDone(): void {
    router.go(0)
  }

  /** 回滚到快照（仅 mod 场景）。*/
  async function rollbackToSnapshot(modId: string, snapId: string): Promise<void> {
    try {
      await api.restoreModSnapshot(modId, snapId)
      router.go(0)
    } catch (e: unknown) {
      console.error('rollback failed', e)
    }
  }

  return { detectTarget, start, recheck, refreshAfterDone, rollbackToSnapshot }
}

function _delay(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms))
}

const _STATUS_RANK: Record<string, number> = { pending: 0, running: 1, done: 2, error: 2 }
function _mergeStepsMonotonic(
  prev: OrchestrationSession['steps'] | undefined,
  incoming: OrchestrationSession['steps'],
): OrchestrationSession['steps'] {
  if (!prev || !prev.length) return incoming
  const prevMap = new Map<string, OrchestrationSession['steps'][number]>()
  for (const st of prev) prevMap.set(String(st.id), st)
  return incoming.map((st) => {
    const prevSt = prevMap.get(String(st.id))
    if (!prevSt) return st
    const prevRank = _STATUS_RANK[String(prevSt.status)] ?? 0
    const inRank = _STATUS_RANK[String(st.status)] ?? 0
    if (inRank >= prevRank) return st
    return { ...st, status: prevSt.status, started_at: prevSt.started_at }
  })
}
