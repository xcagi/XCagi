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
  it('renders advisor Markdown and keeps untrusted HTML inert', async () => {
    const originalPath = location.pathname + location.search + location.hash
    const target = document.createElement('div')
    target.id = 'xc-career-advisor'
    document.body.append(target)
    history.replaceState({}, '', '/solutions.html')
    try {
      const { store, wrapper } = visit()
      store.addMessage({
        id: 'corp-msg-markdown', role: 'assistant',
        content: '**买断**\n\n- 已购软件永久使用\n- [价格](/pricing.html)\n\n<script>alert(1)</script>',
        timestamp: 1,
      })
      await nextTick()
      const body = wrapper.get('.career-advisor-bubble .career-advisor-markdown')
      expect(body.get('strong').text()).toBe('买断')
      expect(body.findAll('li')).toHaveLength(2)
      expect(body.get('a').attributes('href')).toBe('/pricing.html')
      expect(body.find('script').exists()).toBe(false)
      expect(wrapper.get('.career-advisor-suggestion').get('strong').text()).toBe('买断')
      wrapper.unmount()
    } finally {
      history.replaceState({}, '', originalPath)
      target.remove()
    }
  })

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
