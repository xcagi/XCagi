import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { ref } from 'vue'
import AgentChatHistory from './AgentChatHistory.vue'
import { useAgentStore } from '../../stores/agent'
import type { AgentMessage } from '../../types/agent'

vi.mock('vue-router', () => ({ useRoute: () => ({ name: 'home' }) }))
vi.mock('../../corp-butler/corpViewport', () => ({ useCorpMobileViewport: () => ref(false) }))

const message = (id: string, role: AgentMessage['role'] = 'assistant'): AgentMessage => ({
  id, role, content: id, timestamp: 1,
})

beforeEach(() => setActivePinia(createPinia()))

describe('AgentChatHistory scroll continuity', () => {
  it('preserves reader position during reply updates and offers an explicit latest action', async () => {
    const store = useAgentStore()
    store.messages = [message('first')]
    const wrapper = mount(AgentChatHistory, {
      global: { stubs: {
        AgentMessageBubble: true, AgentActionPreview: true, CorpWelcomeBoard: true,
      } },
    })
    await flushPromises()
    const host = wrapper.get('.chat-history')
    const element = host.element as HTMLDivElement
    let height = 800
    Object.defineProperty(element, 'scrollHeight', { configurable: true, get: () => height })
    Object.defineProperty(element, 'clientHeight', { configurable: true, get: () => 200 })
    const scroll = vi.spyOn(element, 'scrollTo').mockImplementation((options?: ScrollToOptions | number) => {
      if (typeof options === 'object') element.scrollTop = Math.min(options.top ?? 0, height - 200)
    })

    element.scrollTop = 100
    await host.trigger('scroll')
    expect(wrapper.find('button[aria-label="查看最新消息"]').exists()).toBe(true)

    store.addMessage(message('assistant-reply'))
    await flushPromises()
    store.updateLastMessage({ content: 'stream continuation', isLoading: true })
    await flushPromises()
    expect(element.scrollTop).toBe(100)

    height = 900
    await wrapper.get('button[aria-label="查看最新消息"]').trigger('click')
    await flushPromises()
    expect(element.scrollTop).toBe(700)
    expect(scroll).toHaveBeenLastCalledWith({ top: 900, behavior: 'instant' })
    expect(wrapper.find('button[aria-label="查看最新消息"]').exists()).toBe(false)

    element.scrollTop = 100
    await host.trigger('scroll')
    store.addMessage(message('my-new-turn', 'user'))
    // A user turn and its assistant placeholder may be appended in one tick.
    store.addMessage({ ...message('new-placeholder'), isLoading: true })
    await flushPromises()
    expect(element.scrollTop).toBe(700)
    wrapper.unmount()
  })

  it('stays pinned through consecutive growing reply chunks and final rendering without a manual jump', async () => {
    const store = useAgentStore()
    store.messages = [message('question', 'user'), { ...message('reply'), isLoading: true }]
    const wrapper = mount(AgentChatHistory, {
      props: { corpMode: true },
      global: { stubs: { AgentMessageBubble: true, AgentActionPreview: true, CorpWelcomeBoard: true } },
    })
    await flushPromises()
    const host = wrapper.get('.chat-history')
    const element = host.element as HTMLDivElement
    let height = 400
    Object.defineProperty(element, 'scrollHeight', { configurable: true, get: () => height })
    Object.defineProperty(element, 'clientHeight', { configurable: true, get: () => 200 })
    const scroll = vi.spyOn(element, 'scrollTo').mockImplementation((options?: ScrollToOptions | number) => {
      if (typeof options === 'object' && options.behavior === 'instant') {
        element.scrollTop = Math.min(options.top ?? 0, height - 200)
      }
    })
    element.scrollTop = 200
    await host.trigger('scroll')

    for (const chunk of ['第一段', '第二段', '第三段']) {
      height += 160
      store.updateLastMessage({ content: store.messages.at(-1)!.content + chunk.repeat(100), isLoading: true })
      await flushPromises()
      expect(scroll).toHaveBeenLastCalledWith({ top: height, behavior: 'instant' })
      expect(element.scrollTop).toBe(height - 200)
      // Simulate the scroll event a browser emits after the programmatic scroll.
      await host.trigger('scroll')
      expect(wrapper.find('button[aria-label="查看最新消息"]').exists()).toBe(false)
    }

    height += 80
    store.updateLastMessage({ isLoading: false })
    await flushPromises()
    expect(element.scrollTop).toBe(height - 200)
    await host.trigger('scroll')
    expect(wrapper.find('button[aria-label="查看最新消息"]').exists()).toBe(false)
    wrapper.unmount()
  })
})


it('keeps all four reception choices with the first greeting and opens the handoff instead of sending a chat turn', async () => {
  const store = useAgentStore()
  store.messages = [message('corp-msg-reception-greeting')]
  const wrapper = mount(AgentChatHistory, {
    props: { corpMode: true, reception: true },
    global: { stubs: { AgentMessageBubble: true, AgentActionPreview: true } },
  })
  const choices = wrapper.get('[aria-label="选择咨询内容"]').findAll('button')
  expect(choices.map(choice => choice.text())).toEqual(['了解 AI 员工', '咨询产品价格', '定制企业方案', '售后与技术支持'])
  await choices[1]!.trigger('click')
  expect(wrapper.emitted('quick')?.[0]).toEqual(['咨询产品价格'])
  await choices[2]!.trigger('click')
  expect(wrapper.emitted('task')?.[0]).toEqual([{ label: '定制企业方案', task: 'advisor_handoff' }])
  store.addMessage(message('我想询价', 'user'))
  await flushPromises()
  expect(wrapper.find('[aria-label="选择咨询内容"]').exists()).toBe(false)
  wrapper.unmount()
})
