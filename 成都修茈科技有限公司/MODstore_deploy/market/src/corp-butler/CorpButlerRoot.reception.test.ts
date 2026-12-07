import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { shallowMount } from '@vue/test-utils'
import CorpButlerRoot from './CorpButlerRoot.vue'
import FloatingAgentPanel from '../components/floating-agent/FloatingAgentPanel.vue'
import { useAgentStore } from '../stores/agent'
import { CORP_RECEPTION_GREETING } from '../content/siteKnowledge'
import { bindCorpReceptionSession } from './corpReceptionSession'
import { speakCorpIntro } from './corpPageIntro'

vi.mock('./corpPageIntro', async (getActual) => ({
  ...await getActual<typeof import('./corpPageIntro')>(),
  speakCorpIntro: vi.fn(async () => {}),
}))

vi.mock('../composables/agent/useCorpAgentEngine', () => ({
  useCorpAgentEngine: () => ({
    async handleInput(question: string) {
      const store = useAgentStore()
      store.addMessage({ id: 'corp-msg-1', role: 'user', content: question, timestamp: 1 })
      store.addMessage({ id: 'corp-msg-2', role: 'assistant', content: '您可以先了解考勤整理。', timestamp: 2 })
    },
    runIntakeTask: vi.fn(),
  }),
}))

function visit() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useAgentStore()
  store.enablePublicReception()
  bindCorpReceptionSession(store, 'reception')
  const wrapper = shallowMount(CorpButlerRoot, {
    props: { reception: true }, global: { plugins: [pinia], stubs: { Teleport: true } },
  })
  return { store, wrapper }
}

beforeEach(() => { localStorage.clear(); sessionStorage.clear() })
afterEach(() => { vi.clearAllMocks(); vi.useRealTimers() })

describe('public reception', () => {
  it('opens immediately on engagement without consent, greets once in text, and restores the same conversation on another page', async () => {
    vi.useFakeTimers()
    const { store, wrapper } = visit()
    await vi.advanceTimersByTimeAsync(1500)
    expect(store.messages).toEqual([])
    store.openPanel()
    expect(store.showPermissionDialog).toBe(false)
    expect(store.isOpen).toBe(true)
    expect(store.consentGiven).toBe(false)
    expect(localStorage.getItem('xc_butler_consent')).toBeNull()
    await nextTick()
    expect(store.messages.map(m => m.content)).toEqual([CORP_RECEPTION_GREETING])
    expect(speakCorpIntro).not.toHaveBeenCalled()
    const panel = wrapper.getComponent(FloatingAgentPanel)
    await panel.props('handleInput')('考勤可以整理吗？')
    expect(speakCorpIntro).not.toHaveBeenCalled()
    store.closePanel()
    store.openPanel()
    await vi.advanceTimersByTimeAsync(1500)
    expect(store.messages.filter(m => m.content === CORP_RECEPTION_GREETING)).toHaveLength(1)
    wrapper.unmount()
    const next = visit()
    next.store.openPanel()
    expect(next.store.messages.map(m => m.role)).toEqual(['assistant', 'user', 'assistant'])
    next.store.clearMessages()
    next.store.closePanel()
    next.store.openPanel()
    expect(next.store.messages).toEqual([])
    next.wrapper.unmount()
  })

  it('reads subsequent replies only while the visitor enables the speaker', async () => {
    const { store, wrapper } = visit()
    store.openPanel()
    await nextTick()
    const panel = wrapper.getComponent(FloatingAgentPanel)
    wrapper.getComponent(FloatingAgentPanel).vm.$emit('toggle-read-aloud')
    await nextTick()
    expect(panel.props('readAloud')).toBe(true)
    expect(speakCorpIntro).not.toHaveBeenCalled()
    await panel.props('handleInput')('了解 AI 员工')
    expect(speakCorpIntro).toHaveBeenCalledOnce()
    wrapper.getComponent(FloatingAgentPanel).vm.$emit('toggle-read-aloud')
    await nextTick()
    expect(wrapper.getComponent(FloatingAgentPanel).props('readAloud')).toBe(false)
    await panel.props('handleInput')('还可以做什么？')
    expect(speakCorpIntro).toHaveBeenCalledOnce()
    wrapper.unmount()
  })
})

describe('online consultation message formatting', () => {
  it('renders assistant Markdown in chat and solution preview while keeping visitor text literal', async () => {
    const previous = location.pathname + location.search + location.hash
    window.history.replaceState({}, '', '/solutions.html')
    const target = document.createElement('div')
    target.id = 'xc-career-advisor'
    document.body.appendChild(target)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useAgentStore()
    const reply = '## 建议方案\n\n**重点**\n\n- 自动化\n- 对账\n\n| 模块 | 建议 |\n| --- | --- |\n| 财务 | 对账 |\n\n[官网](/services.html) <script>literal()</script>'
    store.addMessage({ id: 'visitor', role: 'user', content: '**访客原文**', timestamp: 1 })
    store.addMessage({ id: 'advisor', role: 'assistant', content: reply, timestamp: 2 })
    const wrapper = shallowMount(CorpButlerRoot, {
      global: { plugins: [pinia], stubs: { Teleport: true, MessageBody: false } },
    })
    try {
      await nextTick()
      const chat = wrapper.get('.career-advisor-message--assistant .career-advisor-markdown')
      const preview = wrapper.get('.career-advisor-suggestion')
      for (const body of [chat, preview]) {
        expect(body.get('h2').text()).toBe('建议方案')
        expect(body.get('strong').text()).toBe('重点')
        expect(body.findAll('li')).toHaveLength(2)
        expect(body.get('td').text()).toBe('财务')
        expect(body.get('a').attributes('href')).toBe('/services.html')
        expect(body.find('script').exists()).toBe(false)
      }
      expect(wrapper.get('.career-advisor-message--user p').text()).toBe('**访客原文**')
      await wrapper.get('.career-advisor-message--assistant .career-advisor-text-action').trigger('click')
      expect(wrapper.get('#advisor-plan-summary').element).toHaveProperty('value', reply)
    } finally {
      wrapper.unmount()
      target.remove()
      window.history.replaceState({}, '', previous)
    }
  })
})
