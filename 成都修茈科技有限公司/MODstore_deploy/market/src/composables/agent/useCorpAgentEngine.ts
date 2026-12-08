import { useAgentStore } from '../../stores/agent'
import type { AgentContext, AgentMessage } from '../../types/agent'
import type { QuickAction } from '../../content/siteKnowledge'
import { executeCorpIntakeMatch, matchCorpIntakeIntent, runCorpQuickTask } from './skills/corpIntakeSkill'
import { getCorpPageKnowledge, resolveCorpPageId } from '../../content/siteKnowledge'
import { api } from '../../api'
import { ApiError } from '../../infrastructure/http/client'
import { getOrCreateCorpVisitorId } from '../../corp-butler/corpVisitorId'
import { isPublicAssistantDraft, MAX_PUBLIC_MESSAGES, MAX_PUBLIC_QUESTION_LENGTH, MAX_PUBLIC_REPLY_LENGTH, MAX_PUBLIC_TEXT_LENGTH } from '../../corp-butler/corpReceptionSession'
import { intakeFormPlacementHint } from '../../corp-butler/corpViewport'
import { buildUserMultimodalContent } from '../../utils/visionMultimodal'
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

export function useCorpAgentEngine(options?: { publicSupport?: () => boolean }) {
  const agentStore = useAgentStore()

  const handleInput: AgentHandleInputFn = async (userText, opts) => {
    const text = userText.trim()
    const imageDataUrl = opts?.imageDataUrl?.trim()
    if ((!text && !imageDataUrl) || (agentStore.isLoading && !opts?.skipUserInsert)) return
    const pathname = location.pathname
    const publicSupport = options?.publicSupport?.() === true
    const pageId = publicSupport ? 'customer-service' : resolveCorpPageId(pathname)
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
      pageSummary: publicSupport ? '官网公开产品与客服咨询（未登录，无个人工单权限）' : getCorpPageKnowledge(pageId).title,
      userMessage: displayText,
      history: agentStore.messages,
    }
    try {
      // Only an explicit interaction with the legacy intake form can execute a form skill.
      const intake = !imageDataUrl && pageId === 'contact' && matchCorpIntakeIntent(context)
      const result = intake ? await executeCorpIntakeMatch(intake, context) : null
      const reply = result?.assistantReply ? { content: result.assistantReply } : await tryCorpLlmChat(
        text || '请根据我附带的图片说明一下', pageId, context.pageSummary, context.history, imageDataUrl,
      )
      if (generation !== agentStore.conversationGeneration) return
      agentStore.updateMessage(pending.id, { ...reply, isLoading: false })
      agentStore.setMode('idle')
    } catch (error) {
      if (generation !== agentStore.conversationGeneration) return
      const status = error instanceof ApiError ? error.status : undefined
      const payload = error instanceof ApiError ? error.detail as { detail?: unknown } | null : null
      const incomplete = payload?.detail === INCOMPLETE_REPLY || (error instanceof Error && error.message === INCOMPLETE_REPLY)
      const content = incomplete ? INCOMPLETE_REPLY
        : status === 429 ? '咨询过于频繁，请稍后重试。'
        : status === 408 || status === 504 ? '本轮咨询超时，问题已保留，请重试。'
        : status === 413 || status === 422 ? '本轮问题或会话内容过长、格式不符合要求，请精简后重试。'
        : status === 503 ? '官网咨询助手暂不可用，请稍后重试。'
        : pageId === 'solutions'
          ? '咨询暂不可用，请稍后重试，或在本页提交需求。'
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

function recentCorpTurns(history: AgentMessage[], currentSize: number) {
  const turns: Array<{ question: AgentMessage; reply: AgentMessage; size: number }> = []
  // The last two messages are the current question and its loading indicator.
  for (let i = 1; i < history.length - 2; i++) {
    const question = history[i - 1]
    const reply = history[i]
    if (question.role !== 'user' || reply.role !== 'assistant' || reply.isLoading || reply.isError ||
        reply.publicHistoryUnverified || isPublicAssistantDraft(reply.content) ||
        !question.content.trim() || !reply.content.trim()) continue
    const userSize = Array.from(question.content).length
    const replySize = Array.from(reply.content).length
    if (userSize <= MAX_PUBLIC_QUESTION_LENGTH && replySize <= MAX_PUBLIC_REPLY_LENGTH) {
      turns.push({ question, reply, size: userSize + replySize })
    }
  }
  const first = turns.shift()
  if (!first) return []
  // Reserve the original completed need and the current question. Fill the space
  // between them with recent complete turns without clipping any message.
  let remaining = MAX_PUBLIC_TEXT_LENGTH - currentSize - first.size
  const selected: AgentMessage[] = []
  for (const turn of turns.reverse()) {
    if (selected.length + 5 > MAX_PUBLIC_MESSAGES) break
    if (turn.size > remaining) continue
    selected.unshift(turn.question, turn.reply)
    remaining -= turn.size
  }
  return [first.question, first.reply, ...selected].map(({ role, content }) => ({ role, content }))
}

async function tryCorpLlmChat(
  userText: string,
  pageId: string,
  pageContext: string,
  history: AgentMessage[],
  imageDataUrl?: string | null,
): Promise<Pick<AgentMessage, 'content' | 'manifestRequirements'>> {
  const userSize = Array.from(userText).length
  if (userSize > MAX_PUBLIC_QUESTION_LENGTH || (imageDataUrl?.length || 0) > 7 * 1024 * 1024) {
    throw new ApiError('咨询内容或附件过长', 413)
  }
  const historyMsgs = recentCorpTurns(history, userSize)

  const visitorId = getOrCreateCorpVisitorId()
  const userContent = buildUserMultimodalContent(userText, imageDataUrl ? [imageDataUrl] : [])

  const res = (await api.agentCorpChat({
    messages: [...historyMsgs, { role: 'user', content: userContent }],
    page_id: pageId,
    page_context: pageContext,
    visitor_id: visitorId,
  })) as { content?: string; message?: string; success?: boolean; manifest_draft?: unknown; manifest_requirements?: unknown }

  const text = (res?.content || res?.message || '').trim()
  if (res?.success === false || !text || isPublicAssistantDraft(text)) throw new Error(INCOMPLETE_REPLY)
  if (pageId === 'solutions' && res.manifest_draft) {
    const source = res.manifest_requirements
    const userTurns = [...historyMsgs.filter(m => m.role === 'user').map(m => m.content), userText].slice(-2)
    if (typeof source !== 'string' || !source.trim() ||
        (!userTurns.includes(source) && userTurns.join('\n') !== source)) {
      throw new Error(INCOMPLETE_REPLY)
    }
    return { content: text, manifestRequirements: source }
  }
  return { content: text }
}
