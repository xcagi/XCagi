import { useAgentStore } from '../../stores/agent'
import type { AgentContext, AgentMessage } from '../../types/agent'
import type { QuickAction } from '../../content/siteKnowledge'
import { executeCorpIntakeMatch, matchCorpIntakeIntent, runCorpQuickTask } from './skills/corpIntakeSkill'
import { getCorpPageKnowledge, resolveCorpPageId } from '../../content/siteKnowledge'
import { api } from '../../api'
import { getOrCreateCorpVisitorId } from '../../corp-butler/corpVisitorId'
import { isPublicAssistantDraft, MAX_PUBLIC_MESSAGES, MAX_PUBLIC_MESSAGE_LENGTH } from '../../corp-butler/corpReceptionSession'
import { intakeFormPlacementHint } from '../../corp-butler/corpViewport'
import { buildUserMultimodalContent } from '../../utils/visionMultimodal'
import { ApiError } from '../../infrastructure/http/client'
import type { AgentHandleInputFn } from './agentEngineInjection'

let _msgId = 0
function nextId() {
  return `corp-msg-${Date.now()}-${++_msgId}`
}

function makeUserMsg(content: string): AgentMessage {
  return { id: nextId(), role: 'user', content, timestamp: Date.now() }
}

function makeAssistantMsg(content: string, isLoading = false): AgentMessage {
  return { id: nextId(), role: 'assistant', content, timestamp: Date.now(), isLoading }
}

export function useCorpAgentEngine() {
  const agentStore = useAgentStore()

  const handleInput: AgentHandleInputFn = async (userText, opts) => {
    const text = userText.trim()
    const imageDataUrl = opts?.imageDataUrl?.trim()
    if ((!text && !imageDataUrl) || (agentStore.isLoading && !opts?.skipUserInsert)) return
    const pathname = location.pathname
    const pageId = resolveCorpPageId(pathname)
    const generation = agentStore.conversationGeneration
    const displayText = text || '[图片]'
    if (!opts?.skipUserInsert) {
      agentStore.addMessage(makeUserMsg(displayText))
      agentStore.addMessage(makeAssistantMsg('…', true))
    }
    const pending = agentStore.messages[agentStore.messages.length - 1]
    if (!pending?.isLoading) return
    agentStore.isLoading = true
    agentStore.setMode('thinking')

    const context: AgentContext = {
      route: pathname,
      pageTitle: document.title,
      pageSummary: getCorpPageKnowledge(pageId).title,
      userMessage: displayText,
      history: agentStore.messages.slice(-(MAX_PUBLIC_MESSAGES + 2)),
    }
    try {
      // Only an explicit interaction with the legacy intake form can execute a form skill.
      const intake = !imageDataUrl && pageId === 'contact' && matchCorpIntakeIntent(context)
      const result = intake ? await executeCorpIntakeMatch(intake, context) : null
      const reply = result?.assistantReply || await tryCorpLlmChat(
        text || '请根据我附带的图片说明一下', pageId, context.pageSummary, context.history, imageDataUrl,
      )
      if (generation !== agentStore.conversationGeneration) return
      agentStore.updateMessage(pending.id, { content: reply, isLoading: false })
      agentStore.setMode('idle')
    } catch (error) {
      if (generation !== agentStore.conversationGeneration) return
      const content = pageId === 'solutions'
        ? advisorErrorMessage(error)
        : '这次咨询暂时没有收到答复，请稍后重试。您也可以查看[官网价格](/pricing.html)、[产品介绍](/services.html)，或[联系顾问](/solutions.html)。'
      agentStore.updateMessage(pending.id, { content, isLoading: false, isError: true })
      agentStore.setMode('error')
    } finally {
      if (generation === agentStore.conversationGeneration) agentStore.isLoading = false
    }
  }

  async function runIntakeTask(action: QuickAction): Promise<void> {
    const label = action.label.trim()
    if ((!label && !action.task) || agentStore.isLoading) return
    const generation = agentStore.conversationGeneration

    agentStore.isLoading = true
    agentStore.setMode('thinking')
    if (action.message?.trim()) {
      agentStore.addMessage(makeUserMsg(action.message.trim()))
    } else {
      agentStore.addMessage(makeUserMsg(label))
    }
    const pending = makeAssistantMsg('…', true)
    agentStore.addMessage(pending)

    try {
      const taskResult = await runCorpQuickTask(action)
      if (generation !== agentStore.conversationGeneration) return
      if (taskResult?.assistantReply) {
        agentStore.updateMessage(pending.id, { content: taskResult.assistantReply, isLoading: false })
        return
      }
      if (action.message?.trim()) {
        await handleInput(action.message.trim(), { skipUserInsert: true })
        return
      }
      agentStore.updateMessage(pending.id, { content: `请继续在${intakeFormPlacementHint()}问卷中填写。`, isLoading: false })
    } catch {
      if (generation !== agentStore.conversationGeneration) return
      agentStore.updateMessage(pending.id, { content: '操作暂未完成，请稍后重试。', isLoading: false, isError: true })
      agentStore.setMode('error')
    } finally {
      if (generation === agentStore.conversationGeneration) {
        agentStore.isLoading = false
        if (agentStore.mode === 'thinking') agentStore.setMode('idle')
      }
    }
  }

  return { handleInput, runIntakeTask }
}

const INCOMPLETE_REPLY = '本轮未收到完整答复，请重试。'

function advisorErrorMessage(error: unknown): string {
  if (error instanceof Error && error.message === INCOMPLETE_REPLY) return INCOMPLETE_REPLY
  if (error instanceof ApiError) {
    const payload = error.detail as { detail?: unknown } | null
    if (payload?.detail === INCOMPLETE_REPLY) return INCOMPLETE_REPLY
    if (error.status === 429) return '咨询请求过于频繁，请稍后重试。'
    if (error.status === 408 || error.status === 504) return '本轮咨询等待超时，请重试。'
    if (error.status === 422 || error.status === 413) return '咨询内容过长或附件格式不支持，请编辑问题后重试。'
    if (error.status === 503) return '官网咨询助手暂不可用，请稍后重试。'
  }
  return '咨询暂不可用，请稍后重试，或在本页提交需求。'
}

// Include complete adjacent turns only. A failed question, a legacy answer without
// completion evidence, and the current pending turn are not prior context.
function recentCorpTurns(history: AgentMessage[], currentTextLength: number) {
  const recent: Array<{ role: 'user' | 'assistant'; content: string }> = []
  let remaining = 64000 - currentTextLength
  for (let i = history.length - 3; i >= 1; i--) {
    const reply = history[i]
    const question = history[i - 1]
    if (reply.role !== 'assistant' || reply.isError || reply.isLoading || reply.publicHistoryUnverified ||
        isPublicAssistantDraft(reply.content) || !reply.content.trim() ||
        question.role !== 'user' || !question.content.trim() || question.isError || question.isLoading) continue
    const size = question.content.length + reply.content.length
    if (size > remaining || recent.length + 3 > MAX_PUBLIC_MESSAGES ||
        question.content.length > MAX_PUBLIC_MESSAGE_LENGTH || reply.content.length > MAX_PUBLIC_MESSAGE_LENGTH) break
    recent.unshift({ role: 'user', content: question.content }, { role: 'assistant', content: reply.content })
    remaining -= size
    i--
  }
  return recent
}

async function tryCorpLlmChat(
  userText: string,
  pageId: string,
  pageContext: string,
  history: AgentMessage[],
  imageDataUrl?: string | null,
): Promise<string> {
  if (userText.length > MAX_PUBLIC_MESSAGE_LENGTH || (imageDataUrl?.length || 0) > 8 * 1024 * 1024) {
    throw new ApiError('咨询内容或附件过长', 413)
  }
  const historyMsgs = recentCorpTurns(history, userText.length)
  const visitorId = getOrCreateCorpVisitorId()
  const userContent = buildUserMultimodalContent(userText, imageDataUrl ? [imageDataUrl] : [])

  const res = (await api.agentCorpChat({
    messages: [...historyMsgs, { role: 'user', content: userContent }],
    page_id: pageId,
    page_context: pageContext,
    visitor_id: visitorId,
  })) as { content?: string; message?: string; success?: boolean }

  const text = (res?.content || res?.message || '').trim()
  if (res?.success === false || !text || isPublicAssistantDraft(text)) throw new Error(INCOMPLETE_REPLY)
  return text
}
