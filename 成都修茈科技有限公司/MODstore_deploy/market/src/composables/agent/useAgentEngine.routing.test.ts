import { flushPromises } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { navigateAgentPage } from './agentNavigation'
import { registerBuiltinSkills } from './skills'
import { useAgentEngine } from './useAgentEngine'
import { useAgentStore } from '../../stores/agent'
import { skillRegistry } from '../../utils/agent/agentSkillRegistry'

const { push, chat } = vi.hoisted(() => ({ push: vi.fn(), chat: vi.fn() }))
vi.mock('vue-router', () => ({
  useRouter: () => ({ push }),
  useRoute: () => ({ fullPath: '/orders', name: 'orders' }),
}))
vi.mock('../../api', () => ({ api: { agentButlerChat: chat } }))

beforeEach(() => {
  setActivePinia(createPinia())
  push.mockReset()
  chat.mockReset().mockResolvedValue({ text: '答复已收到', conversation_id: 31 })
  registerBuiltinSkills({ push } as unknown as Parameters<typeof registerBuiltinSkills>[0])
})

describe('小 C 首轮对话和快捷操作', () => {
  it.each(['good morning', '员工任务为什么都失败了？', '请告诉我怎么排查超时', '我收到了一个错误', '请不要打开钱包', '如何购买会员？', '请总结本周员工工作进度', '员工大会记录在哪里？', 'I have a problem', '先打开订单再告诉我有几条'])('把普通对话或复合请求交给模型 %s', async text => {
    await useAgentEngine().handleInput(text)
    expect(chat).toHaveBeenCalledOnce()
    expect(push).not.toHaveBeenCalled()
    expect(useAgentStore().messages.at(-1)?.content).toBe('答复已收到')
  })

  it.each([['请帮我打开订单页面', 'orders'], ['打开钱包', 'wallet'], ['go to wallet-purchased', 'wallet-purchased'], ['去工作台', 'workbench-shell'], ['去首页', 'workbench-home'], ['打开AI市场', 'ai-store']])('直接导航 %s', async (text, name) => {
    await useAgentEngine().handleInput(text)
    expect(push).toHaveBeenCalledExactlyOnceWith({ name })
    expect(chat).not.toHaveBeenCalled()
  })

  it.each([['请帮我找一个销售员工！', '销售'], ['搜索员工：CRM', 'CRM'], ['员工市场', '']])('向全部员工目录传递关键词 %s', async (text, q) => {
    await useAgentEngine().handleInput(text)
    expect(push).toHaveBeenCalledExactlyOnceWith({ name: 'ai-store', query: q ? { nav: 'all', q } : { nav: 'all' } })
    expect(chat).not.toHaveBeenCalled()
  })

  it('拒绝跳转后关键词被替换的同名页面', async () => {
    const router = {
      push, currentRoute: { value: { name: 'ai-store', query: { nav: 'all', q: '旧条件' } } },
    } as unknown as Parameters<typeof navigateAgentPage>[0]
    await expect(navigateAgentPage(router, { name: 'ai-store', query: { nav: 'all', q: '销售' } }))
      .rejects.toThrow('未确认到达目标页面')
  })

  it.each([['这里有什么？', 'builtin:read_page'], ['帮我找一个销售员工', 'builtin:search_employee'], ['购买会员', 'builtin:purchase_plan'], ['我要充值', 'builtin:wallet_recharge'], ['/allhands 核实交付', 'ask_all_hands']])('保留明确快捷操作 %s', (text, id) => {
    expect(skillRegistry.matchByIntent({ userMessage: text, route: '/', pageTitle: '', pageSummary: '', history: [] })?.id).toBe(id)
  })
})

it('导航被阻止时不在旧页面执行后续操作', async () => {
  setActivePinia(createPinia())
  push.mockResolvedValueOnce(new Error('Navigation aborted'))
  chat.mockResolvedValueOnce({ tool_calls: [
    { name: 'navigate', id: 'n', args: { name: 'orders' } },
    { name: 'click', id: 'c', args: { selector: '#submit' } },
  ] })
  const store = useAgentStore()
  const pending = useAgentEngine().handleInput('打开订单并点击按钮')
  await flushPromises()
  try {
    expect(store.pendingAction).toBeNull()
    expect(store.messages.at(-1)?.content).toContain('未执行')
    expect(store.isLoading).toBe(false)
  } finally {
    store.stopRequest()
    await pending
  }
})

it('导航无回执时恢复输入，忽略迟到结果', async () => {
  setActivePinia(createPinia())
  vi.useFakeTimers()
  try {
    let finish!: () => void
    push.mockReturnValueOnce(new Promise<void>(resolve => { finish = resolve }))
    const store = useAgentStore()
    const engine = useAgentEngine()
    void engine.handleInput('打开订单')
    await vi.advanceTimersByTimeAsync(30_000)
    expect(store.isLoading).toBe(false)
    expect(store.messages.at(-1)?.isError).toBe(true)
    const message = store.messages.at(-1)?.content
    finish()
    await vi.advanceTimersByTimeAsync(0)
    expect(store.messages.at(-1)?.content).toBe(message)
  } finally { vi.useRealTimers() }
})

it('每个页面修改都需独立确认，已结束的确认不能清除新确认', async () => {
  document.body.innerHTML = '<input id="title"><button id="apply">应用</button>'
  const click = vi.fn()
  document.getElementById('apply')!.addEventListener('click', click)
  chat.mockResolvedValueOnce({ tool_calls: [
    { name: 'fill', id: 'f', args: { selector: '#title', value: '示例' } },
    { name: 'click', id: 'c', args: { selector: '#apply' } },
  ] })
  const store = useAgentStore()
  const pending = useAgentEngine().handleInput('先填标题然后点击应用')
  try {
    await flushPromises()
    const first = store.pendingAction!
    expect(first.action).toBe('fill')
    first.resolve(true)
    await flushPromises()
    expect((document.getElementById('title') as HTMLInputElement).value).toBe('示例')
    expect(store.pendingAction?.action).toBe('click')
    first.resolve(true)
    expect(store.pendingAction?.action).toBe('click')
    store.pendingAction!.resolve(false)
    await pending
    expect(click).not.toHaveBeenCalled()
    expect(store.isLoading).toBe(false)
    expect(store.messages.at(-1)?.content).toContain('用户已取消')
  } finally {
    store.stopRequest()
    document.body.replaceChildren()
  }
})

it('没有议题的全员大会指令只提示补充问题', async () => {
  await useAgentEngine().handleInput('/allhands')
  expect(useAgentStore().messages.at(-1)?.content).toContain('请告诉我')
  expect(chat).not.toHaveBeenCalled()
})
