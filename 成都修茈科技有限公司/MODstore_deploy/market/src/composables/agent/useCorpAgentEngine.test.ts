import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import { useCorpAgentEngine } from './useCorpAgentEngine'
import { useAgentStore } from '../../stores/agent'
import { api } from '../../api'
import { ApiError } from '../../infrastructure/http/client'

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

  it('uses only the existing public reception path for guest customer support on solutions', async () => {
    vi.stubGlobal('location', { pathname: '/solutions.html', origin: 'https://example.com' } as Location)
    vi.mocked(api.agentCorpChat).mockResolvedValue({ success: true, content: '公开客服答复' })
    await useCorpAgentEngine({ publicSupport: () => true }).handleInput('我想了解安装流程')
    const [request] = vi.mocked(api.agentCorpChat).mock.calls[0]
    expect(request.page_id).toBe('customer-service')
    expect(request.page_context).toContain('无个人工单权限')
    expect(request.messages).toEqual([{ role: 'user', content: '我想了解安装流程' }])
  })

  it('retains customer-authored workflow scope for the specific reply and rejects substituted advisor prose', async () => {
    vi.stubGlobal('location', { pathname: '/solutions.html', origin: 'https://example.com' } as Location)
    const source = '原客户需求：每天按订单号核对回款'
    const store = useAgentStore()
    const { handleInput } = useCorpAgentEngine()
    vi.mocked(api.agentCorpChat).mockResolvedValueOnce({ success: true, content: '收到需求' })
    await handleInput(source)
    const plan = { success: true, content: '1. 小X建议使用包 X', manifest_draft: { steps: [] }, manifest_requirements: source }
    vi.mocked(api.agentCorpChat).mockResolvedValueOnce(plan)
    await handleInput('列出流程和模块清单')
    expect(store.messages[store.messages.length - 1]).toMatchObject({ content: plan.content, manifestRequirements: source })
    vi.mocked(api.agentCorpChat).mockResolvedValueOnce({ ...plan, manifest_requirements: '顾问自行补充的范围' })
    await handleInput('请再给我模块清单')
    expect(store.messages[store.messages.length - 1].isError).toBe(true)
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
    expect(messages.some(m => m.content === '每天有一百单')).toBe(false)
    expect(messages.some(m => m.content === '咨询暂不可用，请稍后重试，或在本页提交需求。')).toBe(false)
    expect(JSON.stringify(request)).not.toContain('private-token')
    expect(store.messages[store.messages.length - 1].content).toBe('可继续讨论库存。')
  })

  it('relays a known incomplete response and retries the same question once per request', async () => {
    vi.stubGlobal('location', { pathname: '/solutions.html', origin: 'https://example.com' } as Location)
    const detail = '本轮未收到完整答复，请重试。'
    vi.mocked(api.agentCorpChat)
      .mockRejectedValueOnce(new ApiError('HTTP 503', 503, { detail }))
      .mockResolvedValueOnce({ success: true, content: '已完整答复。' })
    const engine = useCorpAgentEngine()
    await engine.handleInput('同一问题')
    expect(useAgentStore().messages.at(-1)).toMatchObject({ content: detail, isError: true })
    await engine.handleInput('同一问题')
    expect(vi.mocked(api.agentCorpChat).mock.calls[1][0].messages).toEqual([{ role: 'user', content: '同一问题' }])
  })

  it('keeps more than four complete turns while respecting the shared text budget', async () => {
    const store = useAgentStore()
    for (let i = 0; i < 12; i++) {
      store.addMessage({ id: 'q' + i, timestamp: i, role: 'user', content: '问题 ' + i })
      store.addMessage({ id: 'r' + i, timestamp: i, role: 'assistant', content: String(i).padEnd(7000, '答') })
    }
    vi.mocked(api.agentCorpChat).mockResolvedValue({ success: true, content: '好。' })
    await useCorpAgentEngine().handleInput('当前问题')
    const messages = vi.mocked(api.agentCorpChat).mock.calls[0][0].messages
    expect(messages.length).toBe(19)
    expect(messages[0].content).toBe('问题 0')
    expect(messages[2].content).toBe('问题 4')
    expect(messages.at(-1)?.content).toBe('当前问题')
    expect(messages.reduce((size, message) => size + String(message.content).length, 0)).toBeLessThanOrEqual(64000)
  })

  it('keeps an assistant answer up to 24K and skips an unverified legacy turn', async () => {
    const store = useAgentStore()
    store.addMessage({ id: 'q1', role: 'user', content: '原始需求', timestamp: 1 })
    store.addMessage({ id: 'a1', role: 'assistant', content: '答'.repeat(24000), timestamp: 2 })
    store.addMessage({ id: 'q2', role: 'user', content: '旧问题', timestamp: 3 })
    store.addMessage({ id: 'a2', role: 'assistant', content: '旧记录', publicHistoryUnverified: true, timestamp: 4 })
    vi.mocked(api.agentCorpChat).mockResolvedValue({ success: true, content: '完整答复。' })
    await useCorpAgentEngine().handleInput('当前问题')
    expect(vi.mocked(api.agentCorpChat).mock.calls[0][0].messages.map(m => m.content)).toEqual([
      '原始需求', '答'.repeat(24000), '当前问题',
    ])
  })
})
