import { useAgentStore } from '../../stores/agent'
import type { AgentContext, AgentMessage } from '../../types/agent'
import type { QuickAction } from '../../content/siteKnowledge'
import { executeCorpIntakeMatch, matchCorpIntakeIntent, runCorpQuickTask } from './skills/corpIntakeSkill'
import { getCorpPageKnowledge, resolveCorpPageId } from '../../content/siteKnowledge'
import { api } from '../../api'
import { ApiError } from '../../infrastructure/http/client'
import { getOrCreateCorpVisitorId } from '../../corp-butler/corpVisitorId'
import { isPublicAssistantDraft } from '../../corp-butler/corpReceptionSession'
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
      history: agentStore.messages.slice(-30),
    }
    try {
      // Only an explicit interaction with the legacy intake form can execute a form skill.
      const intake = !imageDataUrl && pageId === 'contact' && matchCorpIntakeIntent(context)
      const result = intake ? await executeCorpIntakeMatch(intake, context) : null
      const reply = result?.assistantReply || await tryCorpLlmChat(
        text || '请根据我附带的图片说明一下', pageId, context.pageSummary, context.history, imageDataUrl,
      )
      if (!reply) throw new Error('empty reply')
      if (generation !== agentStore.conversationGeneration) return
      agentStore.updateMessage(pending.id, { content: reply, isLoading: false })
      agentStore.setMode('idle')
    } catch (error) {
      if (generation !== agentStore.conversationGeneration) return
      const status = error instanceof ApiError ? error.status : undefined
      const content = status === 429 ? '咨询过于频繁，请稍后重试。'
        : status === 408 || status === 504 ? '本轮咨询超时，问题已保留，请重试。'
        : status === 413 || status === 422 ? '本轮问题或会话内容过长、格式不符合要求，请精简后重试。'
        : status === 503 ? '本轮未取得完整答复，问题已保留，请重试。'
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

async function tryCorpLlmChat(
  userText: string,
  pageId: string,
  pageContext: string,
  history: AgentMessage[],
  imageDataUrl?: string | null,
): Promise<string | null> {
  const recent = history.filter((m) =>
      (m.role === 'user' || (m.role === 'assistant' && !isPublicAssistantDraft(m.content))) && !m.isLoading && !m.isError,
    )
    // handleInput 已将本轮用户消息写入 store，最终请求末尾会再加入其多模态正文。
    if (recent[recent.length - 1]?.role === 'user') recent.pop()
    // Keep the original need and most recent turns within the public API budget.
    // Never slice a message mid-sentence to make it fit.
    const first = recent.find(m => m.role === 'user' && m.content.length <= 16000)
    let budget = 48000 - (first?.content.length ?? 0)
    const selected: AgentMessage[] = []
    for (const m of [...recent].reverse()) {
      if (m === first || selected.length >= 18 || m.content.length > 16000) continue
      if (m.content.length > budget) continue
      selected.unshift(m)
      budget -= m.content.length
    }
    if (first) selected.unshift(first)
    const historyMsgs = selected.map((m) => ({ role: m.role as 'user' | 'assistant', content: m.content }))

    const visitorId = getOrCreateCorpVisitorId()
    const userContent = buildUserMultimodalContent(userText, imageDataUrl ? [imageDataUrl] : [])

    const res = (await api.agentCorpChat({
      messages: [...historyMsgs, { role: 'user', content: userContent }],
      page_id: pageId,
      page_context: pageContext,
      visitor_id: visitorId,
    })) as { content?: string; message?: string; success?: boolean }

    const text = (res?.content || res?.message || '').trim()
    return res?.success === false || isPublicAssistantDraft(text) ? null : text || null
}
