import agentRunsApi from '@/api/agentRuns'
import chatApi from '@/api/chat'
import { runHasUncertainReceipt } from './agentRunExecution'
import { readWithDeadline } from './readDeadline'
import { asArray, asRecord, asString } from './typeGuards'

export type DroppedRoundStatus =
  | 'completed'
  | 'failed'
  | 'blocked'
  | 'interrupted'
  | 'unknown'
  | 'running'
  | 'queued'
  | 'waiting_approval'

export interface ActiveChatTurn {
  turnId: string
  runId: string
  taskId?: string
  status: 'running' | 'queued' | 'waiting_approval' | 'paused' | 'blocked'
  message: string
}

interface DroppedRoundPresentation {
  status: DroppedRoundStatus
  text: string
  workflowAction: string
  pendingTextTurn?: boolean
  activeTurn?: ActiveChatTurn
  savedMessage?: Record<string, unknown>
}

export function activeChatTurnStatus(raw: string): ActiveChatTurn['status'] | undefined {
  if (raw === 'waiting_user' || raw === 'waiting_approval') return 'waiting_approval'
  if (raw === 'waiting_input' || raw === 'waiting_auth') return 'blocked'
  if (raw === 'queued' || raw === 'pending') return 'queued'
  if (raw === 'paused' || raw === 'blocked') return raw
  if (['running', 'planning', 'retrying'].includes(raw)) return 'running'
}

export function readActiveChatTurn(value: unknown): ActiveChatTurn | undefined {
  const body = asRecord(value)
  const row = asRecord(body.active_turn || asRecord(body.data).active_turn)
  const turnId = asString(row.turn_id).trim()
  const runId = asString(row.run_id).trim()
  const status = activeChatTurnStatus(asString(row.status).trim().toLowerCase())
  const taskId = asString(row.task_id).trim()
  return turnId && runId && status ? { turnId, runId, status, ...(taskId ? { taskId } : {}), message: asString(row.message).trim() } : undefined
}

export function activeChatTurnMessage(turn: ActiveChatTurn): string {
  if (turn.message) return turn.message
  if (turn.status === 'blocked') return '请先核对原任务的回执，再决定如何继续。'
  if (turn.status === 'waiting_approval') return '原任务正在等待确认。'
  if (turn.status === 'paused') return '原任务已暂停。'
  return turn.status === 'queued' ? '原任务仍在排队。' : '原任务仍在执行，正在读取进度。'
}

// A durable receipt may point to an older row with no embedded turn ID.
// Explicit identities must agree, even when a different field matches first.
function historyReply(value: unknown, turnId: string) {
  const row = asRecord(value)
  if (row.role !== 'assistant' && row.role !== 'ai') return
  let metadata = asRecord(row.metadata)
  if (typeof row.metadata === 'string' && row.metadata.trim()) {
    try { metadata = asRecord(JSON.parse(row.metadata)) } catch { return }
  }
  const summary = asRecord(metadata.summary)
  const ids = [row.turn_id, asRecord(row.ui_payload).turnId, asRecord(metadata.ui).turnId,
    asRecord(metadata.business_harness).turn_id, summary.turn_id].filter(id => id != null && id !== '')
  if (ids.some(id => typeof id !== 'string' || id.trim() !== turnId)) return
  return { row, summary, identified: ids.length > 0 }
}

function referencedReply(rows: unknown[], messageId: number, turnId: string) {
  if (!Number.isSafeInteger(messageId) || messageId <= 0) return
  const matches = rows.filter(value => asRecord(value).id === messageId)
  return matches.length === 1 ? historyReply(matches[0], turnId)?.row : undefined
}

export function droppedRoundPresentation(input: {
  reachable: boolean
  serverStatus?: string | null
  serverText?: string | null
}): DroppedRoundPresentation {
  if (!input.reachable) {
    return {
      status: 'unknown',
      workflowAction: 'unknown',
      text: '连接中断，结果未知。请核对原任务后再决定是否重试，未标记为成功。',
    }
  }
  const status = String(input.serverStatus || '').trim().toLowerCase()
  const text = String(input.serverText || '').trim()
  if ((status === 'completed' || status === 'succeeded') && text) {
    return { status: 'completed', workflowAction: 'completed', text }
  }
  if (status === 'running' || status === 'queued' || status === 'waiting_approval') {
    return {
      status,
      workflowAction: status,
      text: '原任务仍在服务端处理，未标记为成功。请稍后核对，勿重复提交。',
    }
  }
  if (status === 'interrupted') {
    return {
      status: 'interrupted',
      workflowAction: 'interrupted',
      text: '本轮已中断，未标记为成功。请核对原任务后再决定是否重试。',
    }
  }
  if (status === 'failed') {
    return { status: 'failed', workflowAction: 'failed', text: text || '服务端确认本轮失败。' }
  }
  if (status === 'blocked') {
    return { status: 'blocked', workflowAction: 'blocked', text: text || '原任务已阻断，请核对回执。' }
  }
  return {
    status: 'unknown',
    workflowAction: 'unknown',
    text: '连接中断，服务端状态未确认。未标记为成功，请核对原任务，勿重复提交。',
  }
}
function matchingTurnReceipt(body: Record<string, unknown>, turnId: string) {
  const receipt = asRecord(body.turn_receipt)
  if (turnId && asString(receipt.turn_id) === turnId && (asString(receipt.run_id).trim()
    || (receipt.receipt_kind === 'turn' && receipt.durable === true))) return receipt
}

/** History stores turn identity and the outcome in metadata, sometimes as JSON. */
export function droppedRoundFromHistory(conversation: unknown, turnId: string): DroppedRoundPresentation {
  const body = asRecord(conversation)
  if (body.success === false || asRecord(body.data).success === false) return droppedRoundPresentation({ reachable: false })
  const activeTurn = readActiveChatTurn(body)
  const receipt = matchingTurnReceipt(body, turnId)
  const rows = asArray(body.messages ?? asRecord(body.data).messages)
  const savedBlockedReceipt = activeTurn?.status === 'blocked' && receipt
    && typeof receipt.message_id === 'number' && body.durable === true
    && asString(referencedReply(rows, receipt.message_id, turnId)?.content).trim()
  if (activeTurn?.turnId === turnId && !savedBlockedReceipt) {
    const status = activeTurn.status === 'blocked' ? 'unknown' : activeTurn.status === 'paused' ? 'waiting_approval' : activeTurn.status
    return { status, workflowAction: activeTurn.status, text: activeChatTurnMessage(activeTurn), activeTurn }
  }
  if (receipt) {
    const uncertain = receipt.requires_reconciliation === true || receipt.reconciliation_required === true || receipt.outcome_unknown === true
    const presentation = droppedRoundPresentation({
      reachable: true, serverStatus: uncertain ? 'unknown' : asString(receipt.execution_state || receipt.status), serverText: asString(receipt.message),
    })
    const savedMessage = typeof receipt.message_id === 'number' && body.durable === true
      ? referencedReply(rows, receipt.message_id, turnId) : undefined
    return { ...presentation, ...(savedMessage && !uncertain ? { savedMessage: { ...savedMessage, durable: true } } : {}) }
  }
  // A durable text turn can be processing before there is an agent run to watch.
  const pending = asRecord(body.active_turn)
  if (turnId && body.success !== false && pending.turn_id === turnId && pending.receipt_kind === 'turn'
    && pending.durable === true && !pending.run_id && pending.status === 'running') {
    return { status: 'running', workflowAction: 'unknown', pendingTextTurn: true,
      text: '原任务仍在执行，正在核对本轮回复，请勿重复提交。' }
  }
  if (turnId && body.success !== false) {
    for (const raw of [...rows].reverse()) {
      const reply = historyReply(raw, turnId)
      if (!reply?.identified) continue
      const { row, summary } = reply
      const state = asString(summary.status || row.status).trim().toLowerCase()
      const serverStatus = state === 'outcome_unknown' ? 'unknown'
        : summary.success === false && ['completed', 'succeeded'].includes(state) ? 'failed'
        : ['completed', 'succeeded', 'failed', 'interrupted', 'running', 'queued', 'waiting_approval', 'unknown'].includes(state) ? state
        : summary.success === false ? 'failed'
          : summary.success === true && !summary.status && !row.status ? 'completed' : 'unknown'
      return { ...droppedRoundPresentation({ reachable: true, serverStatus, serverText: asString(row.content) }),
        ...(body.durable === true ? { savedMessage: { ...row, durable: true } } : {}) }
    }
  }
  return droppedRoundPresentation({ reachable: true })
}

export function readDroppedTurnHistory(sessionId: string, turnId: string | undefined) {
  return readWithDeadline(
    signal => chatApi.getConversation(sessionId, { turn_id: turnId }, signal),
    8_000, '原对话回执读取超时',
  )
}

/** Read the persisted turn first; only an exact failed run may fill a missing receipt. */
export async function readDroppedRoundOutcome(
  sessionId: string,
  turnId: string | undefined,
  runId: string,
  isActive: () => boolean,
): Promise<ReturnType<typeof droppedRoundPresentation>> {
  let presentation = droppedRoundPresentation({ reachable: false })
  try {
    const convo = await readDroppedTurnHistory(sessionId, turnId)
    presentation = droppedRoundFromHistory(convo, turnId || '')
    // An explicit unknown turn is a receipt, even if one of its runs failed.
    if (turnId && matchingTurnReceipt(asRecord(convo), turnId)) return presentation
  } catch {
    // The original conversation may not be available after disconnecting.
  }
  if (presentation.activeTurn || presentation.status !== 'unknown' || !runId || !isActive()) return presentation
  try {
    const receipt = await readWithDeadline(
      signal => agentRunsApi.getRun(runId, signal),
      8_000, '原任务状态读取超时',
    )
    const run = receipt.data
    if (receipt.success && run?.run_id === runId && run.status === 'failed' && !runHasUncertainReceipt(run)) {
      return droppedRoundPresentation({ reachable: true, serverStatus: run.status, serverText: run.error })
    }
  } catch {
    // Keep the unknown state if the authoritative run cannot be read.
  }
  return presentation
}
