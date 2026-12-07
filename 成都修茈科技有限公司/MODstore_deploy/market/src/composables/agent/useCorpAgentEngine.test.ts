import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import { useCorpAgentEngine } from './useCorpAgentEngine'
import { useAgentStore } from '../../stores/agent'
import { api } from '../../api'

vi.mock('../../api', () => ({
  api: {
    agentCorpChat: vi.fn(),
    agentCorpIntakeFill: vi.fn(),
  },
}))

vi.mock('./skills/corpIntakeSkill', () => ({
  matchCorpIntakeIntent: vi.fn(() => null),
  executeCorpIntakeMatch: vi.fn(),
  runIntakeFillFromMessage: vi.fn(),
  runCorpQuickTask: vi.fn(),
  runIntakeQuickTask: vi.fn(),
}))

describe('useCorpAgentEngine', () => {
  beforeEach(async () => {
    setActivePinia(createPinia())
    vi.mocked(api.agentCorpChat).mockReset()
    const intake = await import('./skills/corpIntakeSkill')
    vi.mocked(intake.matchCorpIntakeIntent).mockReturnValue(null)
    vi.mocked(intake.executeCorpIntakeMatch).mockReset()
    vi.stubGlobal('location', {
      pathname: '/index.html',
      search: '',
      origin: 'https://example.com',
    } as Location)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it.each([
    '你们有哪些产品？', 'XCAGI 是什么？能做什么？', 'XCAGI 多少钱？',
    '每天替客户对账花两个小时', '我们用 Excel 对账，最耗时间的是核对差额', '需要下载，另外想了解定制',
    'Can you help our team reconcile orders?',
  ])('sends the complete visitor question to public reception: %s', async (question) => {
    vi.mocked(api.agentCorpChat).mockResolvedValue({ success: true, content: '公开咨询答复' })
    await useCorpAgentEngine().handleInput(question)
    const [request] = vi.mocked(api.agentCorpChat).mock.calls[0]
    expect(request.messages.filter(message => message.content === question)).toHaveLength(1)
    expect(request.page_id).toBe('home')
    expect(useAgentStore().messages.at(-1)?.content).toBe('公开咨询答复')
  })

  it('prefers intake skill on contact page when matched', async () => {
    const intake = await import('./skills/corpIntakeSkill')
    vi.mocked(intake.matchCorpIntakeIntent).mockReturnValue({ kind: 'review' })
    vi.mocked(intake.executeCorpIntakeMatch).mockResolvedValue({
      success: true,
      message: 'ok',
      assistantReply: '已跳转核对页',
    })
    vi.stubGlobal('location', {
      pathname: '/contact.html',
      search: '',
      origin: 'https://example.com',
    } as Location)

    const { handleInput } = useCorpAgentEngine()
    await handleInput('提交前核对')
    expect(intake.executeCorpIntakeMatch).toHaveBeenCalled()
    expect(api.agentCorpChat).not.toHaveBeenCalled()
    const store = useAgentStore()
    const last = store.messages[store.messages.length - 1]
    expect(last.content).toBe('已跳转核对页')
  })

  it('falls back when corp LLM fails', async () => {
    vi.mocked(api.agentCorpChat).mockRejectedValue(new Error('503'))
    const { handleInput } = useCorpAgentEngine()
    await handleInput('随便问问')
    const store = useAgentStore()
    const last = store.messages[store.messages.length - 1]
    expect(last.isError).toBe(true)
    expect(last.content).toContain('/pricing.html')
    expect(last.content).not.toContain('503')
  })

  it('reuses the failed turn without duplicating the visitor question', async () => {
    vi.mocked(api.agentCorpChat).mockRejectedValueOnce(new Error('503'))
    const engine = useCorpAgentEngine()
    const store = useAgentStore()
    await engine.handleInput('我的原问题')
    const failed = store.messages.at(-1)!
    store.updateMessage(failed.id, { content: '…', isLoading: true, isError: false })
    vi.mocked(api.agentCorpChat).mockResolvedValueOnce({ success: true, content: '完整答复' })
    await engine.handleInput('我的原问题', { skipUserInsert: true })
    expect(store.messages.map(m => m.content)).toEqual(['我的原问题', '完整答复'])
    expect(vi.mocked(api.agentCorpChat).mock.calls[1][0].messages).toEqual([
      { role: 'user', content: '我的原问题' },
    ])
  })

  it('discards a late answer after the visitor clears the conversation', async () => {
    let resolve!: (value: { success: boolean; content: string }) => void
    vi.mocked(api.agentCorpChat).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const engine = useCorpAgentEngine()
    const pending = engine.handleInput('已清除的问题')
    useAgentStore().clearMessages()
    vi.mocked(api.agentCorpChat).mockResolvedValueOnce({ success: true, content: '新的回答' })
    await engine.handleInput('新的问题')
    resolve({ success: true, content: '迟来的旧答复' })
    await pending
    expect(useAgentStore().messages.map(m => m.content)).toEqual(['新的问题', '新的回答'])
  })

  it('keeps each advisor turn once and excludes failed replies from the model history', async () => {
    vi.stubGlobal('location', {
      pathname: '/solutions.html',
      search: '?cs_uid=private-test&cs_t=private-token',
      origin: 'https://example.com',
    } as Location)
    vi.mocked(api.agentCorpChat)
      .mockResolvedValueOnce({ success: true, content: '先了解订单来源。' })
      .mockRejectedValueOnce(new Error('503'))
      .mockResolvedValueOnce({ success: true, content: '可继续讨论库存。' })
    const { handleInput } = useCorpAgentEngine()
    await handleInput('我想优化订单流程')
    await handleInput('每天有一百单')
    const store = useAgentStore()
    expect(store.messages[store.messages.length - 1].isError).toBe(true)
    await handleInput('如何管理库存')
    const request = vi.mocked(api.agentCorpChat).mock.calls[2][0]
    const messages = request.messages
    expect(messages.filter(m => m.content === '如何管理库存')).toHaveLength(1)
    expect(messages.filter(m => m.content === '我想优化订单流程')).toHaveLength(1)
    expect(messages.some(m => m.content === '先了解订单来源。')).toBe(true)
    expect(messages.some(m => m.content === '咨询暂不可用，请稍后重试，或在本页提交需求。')).toBe(false)
    expect(JSON.stringify(request)).not.toContain('private-token')
    expect(store.messages[store.messages.length - 1].content).toBe('可继续讨论库存。')
  })

})
