// Keep the legacy raw-stream transport contract; all other Butler methods share the current API.
import { authHeaders } from './shared'
import { butler } from '../workbench'

export const butlerEndpoints = {
  agentCorpChat: butler.agentCorpChat,
  agentButlerChat: butler.agentButlerChat,
  agentButlerChatStream: (
    payload: {
      messages: unknown[]
      request_id: string
      conversation_id?: number | null
      page_context?: string
    },
    signal?: AbortSignal,
  ) => {
    const headers = new Headers(authHeaders())
    headers.set('Content-Type', 'application/json')
    headers.set('Accept', 'text/event-stream')
    return fetch('/api/agent/butler/chat/stream', {
      method: 'POST',
      headers,
      signal,
      body: JSON.stringify(payload),
    })
  },
  listButlerSkills: butler.listButlerSkills,
  recordButlerAction: butler.recordButlerAction,
  updateButlerSkillActive: butler.updateButlerSkillActive,
  butlerOrchestrateStart: butler.butlerOrchestrateStart,
  butlerAllHandsReportStartSession: butler.butlerAllHandsReportStartSession,
  butlerAllHandsReport: butler.butlerAllHandsReport,
}
