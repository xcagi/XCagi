import { afterEach, describe, expect, it } from 'vitest'
import { createPinia } from 'pinia'
import { useAgentStore } from '../stores/agent'
import type { AgentMessage } from '../types/agent'
import { clearAuthTokens, setAuthTokens } from '../infrastructure/storage/tokenStore'
import { RECEPTION_SESSION_KEY } from '../infrastructure/storage/corpReceptionBoundary'
import { bindCorpReceptionSession, completedPublicQuestions, claimCorpReceptionGreeting, saveCorpAdvisorDraft, suggestCorpAdvisorDraft, takeCorpAdvisorDraft } from './corpReceptionSession'

let stop: (() => void) | undefined
afterEach(() => stop?.())

function open(channel: 'advisor' | 'reception', consent = true) {
  stop?.()
  const store = useAgentStore(createPinia())
  store.consentGiven = consent
  stop = bindCorpReceptionSession(store, channel)
  return store
}

function msg(id: number, role: AgentMessage['role'], content: string): AgentMessage {
  return { id: 'corp-msg-' + id, role, content, timestamp: id }
}

describe('public website conversation continuity', () => {
  it('restores text in the same channel, excludes internal messages and clears history', () => {
    const store = open('reception')
    store.addMessage(msg(1, 'user', '我做门店，想整理库存'))
    store.addMessage({ ...msg(2, 'assistant', '先整理商品清单'), toolCall: { private: true } } as unknown as AgentMessage)
    store.addMessage(msg(3, 'system', '内部'))
    store.addMessage({ ...msg(4, 'assistant', '未收到'), isLoading: true })
    store.addMessage({ ...msg(5, 'assistant', '错误'), isError: true })
    store.addMessage({ ...msg(6, 'user', '内部员工内容'), id: 'workbench-1' })
    expect(open('advisor').messages).toEqual([])
    const restored = open('reception')
    expect(restored.messages).toEqual([msg(1, 'user', '我做门店，想整理库存'), msg(2, 'assistant', '先整理商品清单')])
    expect(suggestCorpAdvisorDraft(restored.messages)).toBe('我做门店，想整理库存')
    expect(suggestCorpAdvisorDraft([
      msg(10, 'user', '我们是十几人的贸易公司，手工做出货单和考勤'),
      msg(11, 'assistant', '先整理流程'),
      msg(12, 'user', '库存也需要核对'),
      msg(13, 'assistant', '继续说'),
      msg(14, 'user', '我们用 Excel'),
      msg(15, 'assistant', '了解'),
      msg(16, 'user', '希望月底少加班'),
    ])).toBe('我们是十几人的贸易公司，手工做出货单和考勤\n库存也需要核对\n我们用 Excel\n希望月底少加班')
    restored.clearMessages()
    expect(open('reception').messages).toEqual([])
    expect(sessionStorage.getItem(RECEPTION_SESSION_KEY)).toBeNull()
  })

  it('restores the questionnaire with its conversation and rejects delayed writes after account replacement', () => {
    const advisor = open('advisor')
    const original = window.XcAdvisorIntakeSession!
    const intake = { fields: { industry: { value: '食品制造', source: 'manual' } } }
    original.write(intake)
    advisor.addMessage(msg(1, 'user', '帮我整理需求'))
    open('reception').clearMessages()
    open('advisor')
    expect(window.XcAdvisorIntakeSession!.read()).toEqual(intake)
    stop?.()
    setAuthTokens({ access_token: 'account-b' })
    open('advisor')
    original.write(intake)
    expect(window.XcAdvisorIntakeSession!.read()).toBeUndefined()
    window.XcAdvisorIntakeSession!.write(intake)
    open('advisor').clearMessages()
    expect(window.XcAdvisorIntakeSession!.read()).toBeUndefined()
  })

  it('drops legacy assistant drafts and preserves complete long replies', () => {
    const store = open('advisor')
    const question = msg(1, 'user', '请解释价格')
    const answer = msg(4, 'assistant', '这是完整答复。'.repeat(900))
    store.addMessage(question)
    store.addMessage(msg(2, 'assistant', 'We need answer based public...'))
    store.addMessage(msg(3, 'assistant', '<think>private draft</think>'))
    store.addMessage(answer)
    expect(open('advisor').messages).toEqual([question, answer])
  })

  it('never silently cuts an overlong handoff or restores an unfinished Markdown fence', () => {
    const store = open('advisor')
    const question = '完整需求'.repeat(600)
    store.addMessage(msg(1, 'user', question))
    store.addMessage(msg(2, 'assistant', '示例如下\n```text\n未完成'))
    expect(suggestCorpAdvisorDraft(store.messages)).toBe(question)
    expect(saveCorpAdvisorDraft(question)).toBe(false)
    expect(open('advisor').messages).toEqual([msg(1, 'user', question)])
    expect(takeCorpAdvisorDraft()).toBe('')
  })

  it('prefills only the reviewed wording one time and never sends an advisor message', () => {
    open('reception').addMessage(msg(1, 'user', '旧的问题'))
    expect(takeCorpAdvisorDraft()).toBe('')
    expect(saveCorpAdvisorDraft(' 我只想先看库存方案 ')).toBe(true)
    expect(open('advisor').messages).toEqual([])
    expect(takeCorpAdvisorDraft()).toBe('我只想先看库存方案')
    expect(takeCorpAdvisorDraft()).toBe('')
    expect(open('reception').messages).toHaveLength(1)
  })

  it('does not expose a guest or previous account transcript when the account changes', () => {
    open('reception').addMessage(msg(1, 'user', '匿名文字'))
    saveCorpAdvisorDraft('匿名摘要')
    stop?.() // Navigating to the account page unloads the public widget.
    setAuthTokens({ access_token: 'account-a' })
    const account = open('reception')
    expect(account.messages).toEqual([])
    expect(takeCorpAdvisorDraft()).toBe('')
    account.addMessage(msg(2, 'user', '我的已登录咨询'))
    stop?.()
    setAuthTokens({ access_token: 'refreshed-account-a' }, true)
    expect(open('reception').messages).toEqual([msg(2, 'user', '我的已登录咨询')])
    stop?.()
    setAuthTokens({ access_token: 'account-b' })
    expect(open('reception').messages).toEqual([])
    stop?.()
    clearAuthTokens()
    expect(open('reception').messages).toEqual([])
  })

  it('keeps the original customer clauses after reload even when answers exceed the message limit', () => {
    let store = open('advisor')
    const questions = ['预算1万元。', '预算上限0元。', ...Array.from({length: 32}, (_, i) => '约束' + i)]
    questions.forEach((text, i) => {
      store.addMessage(msg(2*i, 'user', text))
      store.addMessage(msg(2*i+1, 'assistant', '已记录。'))
      if (i === 18) store = open('advisor')
    })
    const restored = open('advisor').messages
    expect(restored.length).toBeLessThanOrEqual(30)
    expect(completedPublicQuestions(restored).flatMap(t => t.question.content.split('\n'))).toEqual(questions)
    setAuthTokens({ access_token: 'new-account' })
    expect(open('advisor').messages).toEqual([])
  })

  it('marks a full legacy cache with unknown middle turns for explicit reconfirmation', () => {
    const store = open('advisor')
    for (let i = 0; i < 15; i++) {
      store.addMessage(msg(i*2, 'user', i === 0 ? '预算1万元' : '需求'))
      store.addMessage(msg(i*2+1, 'assistant', '已记录'))
    }
    const record = JSON.parse(sessionStorage.getItem(RECEPTION_SESSION_KEY)!)
    record.format = 2
    sessionStorage.setItem(RECEPTION_SESSION_KEY, JSON.stringify(record))
    expect(open('advisor').messages[0].publicHistoryIncomplete).toBe(true)
  })

  it('greets once per session even after clearing the transcript', () => {
    const guest = open('reception')
    expect(claimCorpReceptionGreeting()).toBe(true)
    guest.addMessage({ ...msg(1, 'assistant', '您好'), id: 'corp-msg-reception-greeting' })
    expect(open('reception').messages[0]?.content).toBe('您好')
    expect(claimCorpReceptionGreeting()).toBe(false)
    open('reception').clearMessages()
    expect(open('reception').messages).toEqual([])
    expect(claimCorpReceptionGreeting()).toBe(false)
  })

  it('recovers from invalid state and drops consentless history', () => {
    sessionStorage.setItem(RECEPTION_SESSION_KEY, 'invalid')
    const store = open('reception')
    expect(store.messages).toEqual([])
    store.addMessage(msg(1, 'user', '我的问题'))
    expect(open('reception', false).messages).toEqual([])
    expect(sessionStorage.getItem(RECEPTION_SESSION_KEY)).toBeNull()
  })
  it('retains legacy advisor text as unverified across migration and new messages', () => {
    const store = open('advisor')
    store.addMessage(msg(1, 'user', '旧版问题'))
    store.addMessage(msg(2, 'assistant', '避免出现“同一字段不同表'))
    const record = JSON.parse(sessionStorage.getItem(RECEPTION_SESSION_KEY)!)
    delete record.format
    sessionStorage.setItem(RECEPTION_SESSION_KEY, JSON.stringify(record))
    const migrated = open('advisor')
    expect(migrated.messages[1].publicHistoryUnverified).toBe(true)
    migrated.addMessage(msg(3, 'user', '重新咨询'))
    migrated.addMessage(msg(4, 'assistant', '确认完整。'))
    const restored = open('advisor')
    expect(restored.messages[1].publicHistoryUnverified).toBe(true)
    expect(restored.messages[3].publicHistoryUnverified).toBeUndefined()
  })

})
