import agentRunsApi from './agentRuns'
import type { AgentRunResponse } from './agentRuns'

/** 确认凭证失效时给用户看的提示（#2289）；后端 403 校验保持不变。 */
export const APPROVAL_GRANT_REJECTED_MESSAGE =
  '确认凭证已过期或与当前步骤不匹配，已自动重新获取但仍无法继续。请刷新任务后再点「审批并执行」，或在对话里重新下达指令。'
export const APPROVAL_GRANT_MISSING_MESSAGE = '服务端未提供当前步骤的直接审批凭证。请在原任务详情查看待办事项或审批工作台入口。'

interface ApproveOptions {
  runtimeContext?: Record<string, unknown>
  expectedStepId?: string
  expectedNode?: { node_id?: string; tool_id?: string; action?: string }
  expectedEventId?: string
  onGrant?: (stepId: string, eventId?: string) => void
  /** 取到凭证后、真正继续前再确认调用方仍然有效（如工作区已切换则放弃）。 */
  isCurrent?: () => boolean
}

function isForbidden(error: unknown): boolean {
  return Boolean(error && typeof error === 'object' && (error as { status?: unknown }).status === 403)
}

/**
 * 每次都现取凭证再继续；遇到 403（凭证过期/步骤已变化）时重新获取一次凭证重试，
 * 仍被拒绝则抛出可直接展示的错误，绝不静默失败。调用方失效时返回 null 且不继续。
 */
export async function approveRunWithFreshGrant(runId: string, options: ApproveOptions = {}): Promise<AgentRunResponse | null> {
  let boundStepId = options.expectedStepId
  let boundEventId = options.expectedEventId
  const attempt = async (): Promise<AgentRunResponse | null> => {
    const snapshot = await agentRunsApi.getRun(runId)
    if (options.isCurrent && !options.isCurrent()) return null
    if (snapshot.success === false) throw new Error(snapshot.message || '未能读取原任务')
    const approval = snapshot.approval
    if ((snapshot.data?.run_id && snapshot.data.run_id !== runId)
      || (approval?.run_id && approval.run_id !== runId)) return null
    const grant = String(approval?.grant || '').trim()
    if (!approval || !grant || snapshot.capabilities?.approve === false) throw new Error(APPROVAL_GRANT_MISSING_MESSAGE)
    if (boundStepId && approval.step_id !== boundStepId) return null
    const node = options.expectedNode
    if (node?.node_id && !options.expectedStepId) {
      const step = snapshot.data?.steps?.find(step => step.step_id === approval.step_id)
      if (!step || step.node_id !== node.node_id || (node.tool_id && node.tool_id !== step.tool_id)
        || (node.action && node.action !== step.action)) return null
    }
    const waiting = snapshot.data?.events?.slice().reverse().find(event => event.run_id === runId
      && event.event_type === 'step.waiting_user' && event.data?.step_id === approval.step_id)
    if (waiting && boundEventId && waiting.event_id !== boundEventId) return null
    boundStepId = approval.step_id
    boundEventId ||= waiting?.event_id
    options.onGrant?.(approval.step_id, waiting?.event_id)
    return agentRunsApi.continueRun(runId, {
      approval_grant: grant,
      ...(options.runtimeContext ? { runtime_context: options.runtimeContext } : {}),
    })
  }
  try {
    return await attempt()
  } catch (error) {
    if (!isForbidden(error)) throw error
  }
  try {
    return await attempt()
  } catch (error) {
    if (isForbidden(error)) throw new Error(APPROVAL_GRANT_REJECTED_MESSAGE)
    throw error
  }
}
