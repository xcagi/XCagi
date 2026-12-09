import { watch } from 'vue'
import type { useAgentStore } from '../stores/agent'
import type { AgentMessage } from '../types/agent'
import { getAccessToken, getRefreshToken } from '../infrastructure/storage/tokenStore'
import { RECEPTION_OWNER_KEY, RECEPTION_SESSION_KEY } from '../infrastructure/storage/corpReceptionBoundary'

type Channel = 'reception' | 'advisor'
type Conversation = {
  owner: string
  reception: AgentMessage[]
  advisor: AgentMessage[]
  handoff: string
  greeted: boolean
  previewed?: boolean
  intake?: Record<string, unknown>
}

declare global {
  interface Window {
    XcAdvisorIntakeSession?: {
      read: () => Record<string, unknown> | undefined
      write: (draft?: Record<string, unknown>) => void
    }
  }
}

export const MAX_PUBLIC_MESSAGES = 30
export const MAX_PUBLIC_QUESTION_LENGTH = 16000
export const MAX_PUBLIC_REPLY_LENGTH = 24000
export const MAX_PUBLIC_TEXT_LENGTH = 64000
export const MAX_ADVISOR_DRAFT = 2000

// Legacy browser caches may contain pre-fix assistant drafts. Do not restore
// or resend those as conversation history, while retaining legitimate English replies.
export function isPublicAssistantDraft(content: string): boolean {
  return /<\s*\/?\s*(?:think|thinking|reasoning|analysis)\b|^\s*(?:we need (?:to )?(?:answer|respond|craft|provide)|let['’]s craft (?:a |the )?(?:reply|response|answer)|analysis\s*:|internal (?:reasoning|thoughts?)\s*:)/im.test(content)
}

function getOwner(): string {
  const account = Boolean(getAccessToken() || getRefreshToken())
  let marker = localStorage.getItem(RECEPTION_OWNER_KEY)
  if (!marker) {
    marker = Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16).padStart(8, '0')).join('')
    localStorage.setItem(RECEPTION_OWNER_KEY, marker)
  }
  return (account ? 'account:' : 'guest:') + marker
}

/** Only completed public exchanges may enter a new request or its compacted prefix. */
export function completedPublicQuestions(messages: AgentMessage[]): Array<{ question: AgentMessage; reply?: AgentMessage }> {
  return messages.flatMap<{ question: AgentMessage; reply?: AgentMessage }>((question, index) => {
    if (question.role !== 'user' || !question.content.trim() || question.isLoading || question.isError ||
        Array.from(question.content).length > MAX_PUBLIC_QUESTION_LENGTH) return []
    if (question.publicContextOnly) return [{ question }]
    const reply = messages[index + 1]
    if (reply?.role !== 'assistant' || reply.isLoading || reply.isError || reply.publicHistoryUnverified ||
        !reply.content.trim() || isPublicAssistantDraft(reply.content) ||
        Array.from(reply.content).length > MAX_PUBLIC_REPLY_LENGTH) return []
    return [{ question, reply }]
  })
}

function publicMessages(value: unknown, legacyAdvisor = false): AgentMessage[] {
  if (!Array.isArray(value)) return []
  // Restrict persistence to messages produced by the public chat engine. Page
  // narration, workbench tools and structured action metadata never cross pages.
  const messages = value.filter((m): m is AgentMessage => Boolean(
    m && typeof m.id === 'string' && m.id.startsWith('corp-msg-')
    && (m.role === 'user' || m.role === 'assistant') && !m.isLoading && !m.isError
    && typeof m.content === 'string' && m.content.trim() && Number.isFinite(m.timestamp)
    && Array.from(m.content).length <= (m.role === 'user' ? MAX_PUBLIC_QUESTION_LENGTH : MAX_PUBLIC_REPLY_LENGTH)
    && (m.role !== 'assistant' || (!isPublicAssistantDraft(m.content) && ((m.content.match(/^\s*```/gm)?.length ?? 0) % 2 === 0)))
  )).map(({ id, role, content, timestamp, publicHistoryUnverified, publicContextOnly, publicHistoryIncomplete, manifestRequirements }) => ({
    id: id.slice(0, 100), role, content, timestamp,
    ...(role === 'user' && publicContextOnly === true ? { publicContextOnly: true } : {}),
    ...(role === 'user' && publicHistoryIncomplete === true ? { publicHistoryIncomplete: true } : {}),
    ...(role === 'assistant' && !legacyAdvisor && typeof manifestRequirements === 'string' &&
        manifestRequirements.trim() && Array.from(manifestRequirements).length <= MAX_PUBLIC_TEXT_LENGTH
      ? { manifestRequirements } : {}),
    ...(role === 'assistant' && (legacyAdvisor || publicHistoryUnverified === true) ? { publicHistoryUnverified: true } : {}),
  }))
  if (messages.length <= MAX_PUBLIC_MESSAGES) return messages
  let tail = messages.length - MAX_PUBLIC_MESSAGES + 1
  // Do not split an answered user question across the compact prefix and the tail.
  if (messages[tail]?.role === 'assistant' && messages[tail - 1]?.role === 'user') tail++
  const older = messages.slice(0, tail)
  const questions = completedPublicQuestions(older).map(turn => turn.question)
  const retained = messages.slice(tail)
  if (!questions.length) return retained
  const content = questions.map(question => question.content).join('\n')
  const incomplete = questions.some(question => question.publicHistoryIncomplete)
    || Array.from(content).length > MAX_PUBLIC_QUESTION_LENGTH
  const first = questions[0]
  return [{
    ...first, content: incomplete ? first.content : content, publicContextOnly: true,
    ...(incomplete ? { publicHistoryIncomplete: true } : {}),
  }, ...retained]
}

function restoredMessages(value: unknown, format: unknown, advisor: boolean) {
  const messages = publicMessages(value, advisor && format !== 2 && format !== 3)
  // The old cache could retain only the first pair and the tail with no omission marker.
  if (format !== 3 && Array.isArray(value) && value.length >= MAX_PUBLIC_MESSAGES) {
    const first = messages.find(message => message.role === 'user')
    if (first) first.publicHistoryIncomplete = true
  }
  return messages
}

function read(): Conversation {
  const owner = getOwner()
  const raw = sessionStorage.getItem(RECEPTION_SESSION_KEY)
  if (raw) {
    try {
      const record = JSON.parse(raw)
      if (record?.owner === owner) {
        return {
          owner,
          ...(record.intake && typeof record.intake === 'object' && !Array.isArray(record.intake)
            ? { intake: record.intake } : {}),
          reception: restoredMessages(record.reception, record.format, false),
          advisor: restoredMessages(record.advisor, record.format, true),
          greeted: record.greeted === true,
          previewed: record.previewed === true,
          handoff: typeof record.handoff === 'string' ? record.handoff.slice(0, MAX_ADVISOR_DRAFT) : '',
        }
      }
    } catch { /* Discard malformed or unrelated state. */ }
    sessionStorage.removeItem(RECEPTION_SESSION_KEY)
  }
  return { owner, reception: [], advisor: [], handoff: '', greeted: false }
}

function write(conversation: Conversation) {
  if (conversation.greeted || conversation.previewed || conversation.reception.length || conversation.advisor.length || conversation.handoff || conversation.intake) {
    sessionStorage.setItem(RECEPTION_SESSION_KEY, JSON.stringify({ ...conversation, format: 3 }))
  } else {
    sessionStorage.removeItem(RECEPTION_SESSION_KEY)
  }
}

export function claimCorpReceptionGreeting(): boolean {
  try {
    const record = read()
    if (record.greeted) return false
    record.greeted = true
    write(record)
    return true
  } catch {
    return true
  }
}

/** Claim a preview once per owner-bound tab; it does not consume the panel greeting. */
export function claimCorpReceptionPreview(): boolean {
  try {
    const record = read()
    if (record.previewed || record.greeted || record.reception.length) return false
    record.previewed = true
    write(record)
    return true
  } catch {
    // Do not repeat unsolicited prompts if the session cannot remember dismissal.
    return false
  }
}

/** Retained visitor-authored questions form an editable draft, never a forwarded transcript. */
export function suggestCorpAdvisorDraft(messages: AgentMessage[]): string {
  return publicMessages(messages).filter(m => m.role === 'user' && m.content !== '[图片]')
    .map(m => m.content).join('\n')
}

export function saveCorpAdvisorDraft(text: string): boolean {
  try {
    const record = read()
    if (text.trim().length > MAX_ADVISOR_DRAFT) return false
    record.handoff = text.trim()
    write(record)
    return true
  } catch {
    return false
  }
}

export function takeCorpAdvisorDraft(): string {
  try {
    const record = read()
    const text = record.handoff
    record.handoff = ''
    write(record)
    return text
  } catch {
    return ''
  }
}

/** Installed only in the independent public website, before any component renders. */
export function bindCorpReceptionSession(store: ReturnType<typeof useAgentStore>, channel: Channel): (() => void) | undefined {
  let owner: string
  try {
    owner = getOwner()
    if (store.canOpenPanel) store.messages = read()[channel]
    else sessionStorage.removeItem(RECEPTION_SESSION_KEY)
  } catch {
    return
  }

  // The static questionnaire shares this tab's existing account-bound conversation.
  // Capture the owner so a delayed form update cannot write into a new login.
  const intakeSession: NonNullable<Window['XcAdvisorIntakeSession']> = {
    read() {
      try {
        if (store.canOpenPanel && getOwner() === owner) return read().intake
      } catch { /* Storage is optional. */ }
    },
    write(draft) {
      try {
        if (!store.canOpenPanel || getOwner() !== owner) return
        const record = read()
        record.intake = draft
        write(record)
      } catch { /* The visitor can continue with the in-memory form. */ }
    },
  }
  window.XcAdvisorIntakeSession = intakeSession
  window.dispatchEvent(new Event('xc-advisor-intake-session-ready'))

  const update = (clear: boolean) => {
    try {
      const record = read()
      if (record.owner !== owner || !store.canOpenPanel) return
      record[channel] = clear ? [] : publicMessages(store.messages)
      if (clear) {
        record.handoff = ''
        if (channel === 'advisor') {
          delete record.intake
          window.dispatchEvent(new Event('xc-advisor-intake-clear'))
        }
      }
      write(record)
    } catch { /* Continue in-memory when sessionStorage is full or disabled. */ }
  }
  const stopWatch = watch(() => store.messages, () => update(false), { flush: 'sync' })
  const stopActions = store.$onAction(({ name }) => { if (name === 'clearMessages') update(true) })

  const verifyOwner = () => {
    try {
      if (getOwner() !== owner) {
        store.clearMessages()
        window.location.reload()
      }
    } catch { /* No persisted identity is available. */ }
  }
  function storageChanged(event: StorageEvent) {
    if (event.key === RECEPTION_OWNER_KEY || event.key === null) verifyOwner()
  }
  function restoreFromBackForwardCache(event: PageTransitionEvent) {
    if (!event.persisted) return
    verifyOwner()
    try {
      const record = read()
      if (record.owner === owner && store.canOpenPanel) store.messages = record[channel]
    } catch { /* Keep this page usable without storage. */ }
  }
  window.addEventListener(RECEPTION_OWNER_KEY, verifyOwner)
  window.addEventListener('storage', storageChanged)
  window.addEventListener('pageshow', restoreFromBackForwardCache)
  return () => {
    if (window.XcAdvisorIntakeSession === intakeSession) delete window.XcAdvisorIntakeSession
    stopWatch()
    stopActions()
    window.removeEventListener(RECEPTION_OWNER_KEY, verifyOwner)
    window.removeEventListener('storage', storageChanged)
    window.removeEventListener('pageshow', restoreFromBackForwardCache)
  }
}
