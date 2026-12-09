import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { DOMWrapper, flushPromises, shallowMount } from '@vue/test-utils'
import CorpButlerRoot from './CorpButlerRoot.vue'
import { bindCorpReceptionSession } from './corpReceptionSession'
import { useAgentStore } from '../stores/agent'
import { api } from '../api'
import { RECEPTION_SESSION_KEY } from '../infrastructure/storage/corpReceptionBoundary'
import type { ContactIntakeState } from './contactIntakeBridge'

vi.mock('../api', async (getActual) => {
  const actual = await getActual<typeof import('../api')>()
  return { ...actual, api: { ...actual.api, agentCorpIntakeFill: vi.fn() } }
})

vi.mock('../composables/agent/useCorpAgentEngine', () => ({
  useCorpAgentEngine: () => ({
    async handleInput(question: string) {
      const store = useAgentStore()
      const id = store.messages.length
      store.addMessage({ id: `corp-msg-user-${id}`, role: 'user', content: question, timestamp: id + 1 })
      store.addMessage({ id: `corp-msg-reply-${id}`, role: 'assistant',
        content: '建议先核对出货单和库存，再整理月底考勤。', timestamp: id + 2 })
    },
    runIntakeTask: vi.fn(),
  }),
}))

const siteRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../../..')
const html = readFileSync(resolve(siteRoot, 'solutions.html'), 'utf8')
const intakeScript = readFileSync(resolve(siteRoot, 'contact-intake.js'), 'utf8')
const customerFacts = '我是企业负责人，我们公司主要做电子配件批发，我平时主要忙出货单 Excel、核对库存和月底考勤'
type IntakeReply = { success: boolean; draft: Partial<ContactIntakeState> }

let wrapper: ReturnType<typeof shallowMount> | undefined
let originalPath = ''
const removePageListeners: Array<() => void> = []
const finishRequests: Array<() => void> = []

function pendingExtraction() {
  let resolve!: (value: IntakeReply) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<IntakeReply>((done, fail) => { resolve = done; reject = fail })
  finishRequests.push(() => resolve({ success: true, draft: {} }))
  vi.mocked(api.agentCorpIntakeFill).mockReturnValue(promise)
  return { resolve, reject }
}

function field(name: string) {
  return document.querySelector<HTMLInputElement | HTMLTextAreaElement>(`#contact-form [name="${name}"]`)!
}

function selectedRole() {
  return [...document.querySelectorAll<HTMLInputElement>('#contact-form [name="userRole"]')]
    .find(input => input.checked)?.value
}

function notice() {
  return document.getElementById('advisor-intake-notice')!
}

async function flushUi() {
  await flushPromises()
  await nextTick()
}

async function edit(name: string, value: string) {
  await new DOMWrapper(field(name)).setValue(value)
}

async function chooseRole(value: string) {
  const input = [...document.querySelectorAll<HTMLInputElement>('#contact-form [name="userRole"]')]
    .find(option => option.value === value)!
  // happy-dom 21 retains :checked query results after a radio property change.
  // Invalidate that fixture cache before the real click/input/change handlers.
  document.getElementById('contact-form')!.setAttribute('data-test-interaction', `manual-role-${value}`)
  input.click()
  await flushUi()
  expect(selectedRole()).toBe(value)
}

async function visit(restoredQuestion?: string) {
  history.replaceState({}, '', '/solutions.html')
  const page = new DOMParser().parseFromString(html.match(/<main\b[^>]*>[\s\S]*<\/main>/i)![0], 'text/html')
  document.body.append(document.importNode(page.querySelector('main')!, true))

  // Execute the actual static questionnaire, including its DOMContentLoaded
  // setup. Track only global page listeners so each fixture can be torn down.
  const addDocumentListener = document.addEventListener.bind(document)
  vi.spyOn(document, 'addEventListener').mockImplementation((type, listener, options) => {
    addDocumentListener(type, listener, options)
    removePageListeners.push(() => document.removeEventListener(type, listener, options))
  })
  const addWindowListener = window.addEventListener.bind(window)
  vi.spyOn(window, 'addEventListener').mockImplementation((type, listener, options) => {
    addWindowListener(type, listener, options)
    removePageListeners.push(() => window.removeEventListener(type, listener, options))
  })
  const healthFetch = vi.fn(async (input: RequestInfo | URL) => {
    expect(String(input)).toBe('/api/health')
    return new Response('{}', { status: 200 })
  })
  // The health probe is the only network dependency of questionnaire setup.
  // The bridge, field listeners, navigation and draft application stay real.
  new Function('fetch', intakeScript)(healthFetch)
  document.dispatchEvent(new Event('DOMContentLoaded'))
  await flushUi()
  expect(window.XcContactIntake).toBeDefined()
  expect(document.getElementById('contact-form')?.dataset.intakeReady).toBe('true')

  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useAgentStore()
  store.enablePublicReception()
  if (restoredQuestion) {
    const stop = bindCorpReceptionSession(store, 'advisor')
    store.addMessage({ id: 'corp-msg-restored-user', role: 'user', content: restoredQuestion, timestamp: 1 })
    store.addMessage({ id: 'corp-msg-restored-reply', role: 'assistant', content: '可以先整理业务需求。', timestamp: 2 })
    stop?.()
    store.messages = []
  }
  const mountPoint = document.createElement('div')
  document.body.append(mountPoint)
  wrapper = shallowMount(CorpButlerRoot, {
    attachTo: mountPoint,
    props: { reception: true },
    global: { plugins: [pinia], stubs: { Teleport: false } },
  })
  await flushUi()
  return store
}

async function send(question = customerFacts) {
  const input = document.getElementById('career-advisor-input') as HTMLTextAreaElement
  await new DOMWrapper(input).setValue(question)
  await new DOMWrapper(input).trigger('keydown', { key: 'Enter' })
  await flushUi()
}

async function confirmRequirements() {
  const action = [...document.querySelectorAll<HTMLButtonElement>('.career-advisor-message-actions button')]
    .find(button => button.textContent === '整理业务需求')!
  expect(action).toBeDefined()
  await new DOMWrapper(action).trigger('click')
  const confirm = document.querySelector<HTMLButtonElement>('.career-advisor-plan button[type="submit"]')!
  expect(confirm.textContent).toBe('确认并填写')
  await new DOMWrapper(confirm).trigger('click')
  await flushUi()
  expect(document.getElementById('enterprise-intake')?.hidden).toBe(false)
  expect(window.XcContactIntake?.getCurrentStepId()).toBe('profile')
}

function expectKnownProfile() {
  expect(selectedRole()).toBe('企业负责人')
  expect(field('industry').value).toContain('电子配件批发')
  for (const detail of ['出货单 Excel', '核对库存', '月底考勤']) {
    expect(field('roleSummary').value).toContain(detail)
  }
}

function disposeVisit() {
  wrapper?.unmount()
  wrapper = undefined
  for (const remove of removePageListeners.splice(0)) remove()
  delete window.XcContactIntake
  delete window.XcAdvisorIntakeSession
  document.body.innerHTML = ''
  vi.restoreAllMocks()
}

beforeEach(() => {
  originalPath = location.pathname + location.search + location.hash
  localStorage.clear()
  sessionStorage.clear()
  document.body.innerHTML = ''
  delete window.XcContactIntake
  delete window.XcAdvisorIntakeSession
  vi.mocked(api.agentCorpIntakeFill).mockReset()
})

afterEach(async () => {
  for (const finish of finishRequests.splice(0)) finish()
  await flushUi()
  disposeVisit()
  history.replaceState({}, '', originalPath)
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('consultation to the real enterprise questionnaire', () => {
  it('fills all three known profile fields before the pending extraction returns and reuses that request on confirmation', async () => {
    const request = pendingExtraction()
    await visit()
    await send()
    expect(api.agentCorpIntakeFill).toHaveBeenCalledTimes(1)
    await confirmRequirements()

    // This is the reported failure: the actual DOM must already contain the
    // customer's facts while the model request is still unresolved.
    expectKnownProfile()
    expect(api.agentCorpIntakeFill).toHaveBeenCalledTimes(1)
    request.resolve({ success: true, draft: {
      userRole: '财务', industry: '模型误判的制造业', roleSummary: '模型误判的采购工作',
      sampleDesc: '已有电子配件出货单 Excel 样例',
    } })
    await flushUi()
    expect(field('sampleDesc').value).toContain('出货单 Excel 样例')
    expectKnownProfile()
    expect(notice().textContent).not.toContain('正在')

    await confirmRequirements()
    expectKnownProfile()
    expect(api.agentCorpIntakeFill).toHaveBeenCalledTimes(1)
  })

  it('preserves manual selections, corrections and intentional clears when a delayed draft arrives', async () => {
    const request = pendingExtraction()
    await visit()
    await send()
    await confirmRequirements()
    expectKnownProfile()

    await chooseRole('财务')
    await edit('industry', '客户手动更正的业务')
    await edit('roleSummary', '')
    expect(selectedRole()).toBe('财务')
    expect(window.XcContactIntake?.getAdvisorManualFacts?.()).toMatchObject({
      userRole: '财务', industry: '客户手动更正的业务', roleSummary: '',
    })
    request.resolve({ success: true, draft: {
      userRole: '企业负责人', industry: '模型返回的旧业务', roleSummary: '不应恢复已清空的工作说明',
      sampleDesc: '可继续补入的样例信息',
    } })
    await flushUi()
    expect(selectedRole()).toBe('财务')
    expect(field('industry').value).toBe('客户手动更正的业务')
    expect(field('roleSummary').value).toBe('')
    expect(field('sampleDesc').value).toBe('可继续补入的样例信息')

    await confirmRequirements()
    expect(selectedRole()).toBe('财务')
    expect(field('industry').value).toBe('客户手动更正的业务')
    expect(field('roleSummary').value).toBe('')
    expect(api.agentCorpIntakeFill).toHaveBeenCalledTimes(1)
  })

  it('keeps the known facts and ends the pending notice when extraction fails', async () => {
    const request = pendingExtraction()
    await visit()
    await send()
    await confirmRequirements()
    request.reject(Object.assign(new Error('Service unavailable'), { status: 503 }))
    await flushUi()
    expectKnownProfile()
    expect(notice().textContent).not.toContain('正在')
    expect(notice().textContent).toMatch(/暂不可用|未完成|超时|已保留/)
  })

  it('finishes the notice after 12 seconds and ignores a response arriving after the deadline', async () => {
    const request = pendingExtraction()
    await visit()
    vi.useFakeTimers()
    await send()
    await confirmRequirements()
    expectKnownProfile()
    await vi.advanceTimersByTimeAsync(12_001)
    await flushUi()
    expectKnownProfile()
    expect(notice().textContent).not.toContain('正在')
    expect(notice().textContent).toMatch(/暂不可用|未完成|超时|已保留/)

    await edit('industry', '超时后客户填写')
    request.resolve({ success: true, draft: { industry: '过期结果', sampleDesc: '过期结果不应填入' } })
    await flushUi()
    expect(field('industry').value).toBe('超时后客户填写')
    expect(field('sampleDesc').value).toBe('')
    expect(notice().textContent).not.toContain('正在')
  })

  it('fills directly from restored customer messages without a preceding live extraction', async () => {
    pendingExtraction()
    const store = await visit(customerFacts)
    expect(store.messages.map(message => message.content)).toContain(customerFacts)
    expect(api.agentCorpIntakeFill).not.toHaveBeenCalled()
    await confirmRequirements()
    expectKnownProfile()
    expect(api.agentCorpIntakeFill).toHaveBeenCalledTimes(1)
  })

  it('leaves an unknown role unselected while retaining the stated business and daily work', async () => {
    pendingExtraction()
    await visit()
    await send('我们公司主要做电子配件批发，我平时主要忙出货单 Excel、核对库存和月底考勤')
    await confirmRequirements()
    expect(selectedRole()).toBeUndefined()
    expect(field('industry').value).toContain('电子配件批发')
    expect(field('roleSummary').value).toContain('出货单 Excel')
    expect(field('roleSummary').value).toContain('月底考勤')
  })

  it('clears an automatic role after the customer explicitly retracts it in a later turn', async () => {
    pendingExtraction()
    await visit()
    await send()
    await confirmRequirements()
    expect(selectedRole()).toBe('企业负责人')

    await send('刚才说错了，我不是企业负责人，我的岗位暂未说明')
    expect(selectedRole()).toBeUndefined()
    expect(field('industry').value).toContain('电子配件批发')
    expect(field('roleSummary').value).toContain('月底考勤')
    expect(api.agentCorpIntakeFill).toHaveBeenCalledTimes(2)
  })

  it('retains a manually corrected role when the customer retracts the former automatic role', async () => {
    pendingExtraction()
    await visit()
    await send()
    await confirmRequirements()
    await chooseRole('财务')

    await send('刚才说错了，我不是企业负责人，我的岗位暂未说明')
    expect(selectedRole()).toBe('财务')
    expect(window.XcContactIntake?.getAdvisorManualFacts?.()).toMatchObject({ userRole: '财务' })
    expect(api.agentCorpIntakeFill).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['我不再核对库存。', '整理订单'],
    ['我不再核对库存，是整理考勤。', '整理订单，是整理考勤'],
    ['我不再处理采购。', '我每天核对库存，整理订单'],
    ['我不再核对库存，我不再整理订单。', ''],
    ['日常工作：待补充', ''],
  ])('retains only the stated work after %s and ignores conflicting model facts', async (correction, expected) => {
    const first = pendingExtraction()
    await visit()
    await send('我每天核对库存，整理订单。')
    expect(field('roleSummary').value).toBe('我每天核对库存，整理订单')
    const latest = pendingExtraction()
    await send(correction)
    expect(field('roleSummary').value).toBe(expected)
    latest.resolve({ success: true, draft: { roleSummary: '错误恢复的核对库存', sampleDesc: '本轮补充样例' } })
    await flushUi()
    first.resolve({ success: true, draft: { roleSummary: '过期库存任务', sampleDesc: '过期样例' } })
    await flushUi()
    expect(field('roleSummary').value).toBe(expected)
    expect(field('sampleDesc').value).toBe('本轮补充样例')
    expect(JSON.parse(sessionStorage.getItem(RECEPTION_SESSION_KEY)!).intake?.fields?.roleSummary?.value ?? '').toBe(expected)
  })

  it('allows the current model to resolve an ambiguous partial retraction without accepting an older response', async () => {
    const old = pendingExtraction()
    await visit()
    await send('我每天核对库存和整理订单。')
    const current = pendingExtraction()
    await send('我不再核对库存。')
    expect(field('roleSummary').value).toBe('我每天核对库存和整理订单')
    current.resolve({ success: true, draft: { roleSummary: '整理订单' } })
    await flushUi()
    old.resolve({ success: true, draft: { roleSummary: '过期库存工作', sampleDesc: '过期样例' } })
    await flushUi()
    expect(field('roleSummary').value).toBe('整理订单')
    expect(field('sampleDesc').value).toBe('')
  })

  it.each(['客户手填的独立工作', ''])('preserves the manual work value %j across a later partial retraction', async (manual) => {
    pendingExtraction()
    await visit()
    await send('我每天核对库存，整理订单。')
    await edit('roleSummary', manual)
    const current = pendingExtraction()
    await send('我不再核对库存。')
    current.resolve({ success: true, draft: { roleSummary: '整理订单' } })
    await flushUi()
    expect(field('roleSummary').value).toBe(manual)
    expect(window.XcContactIntake?.getAdvisorManualFacts?.()).toMatchObject({ roleSummary: manual })
  })

  it.each([false, true])('restores the corrected work and manual-clear ownership after a page reload (manual=%s)', async (manual) => {
    const first = pendingExtraction()
    await visit()
    await send('我每天核对库存，整理订单。')
    first.resolve({ success: true, draft: {} })
    await flushUi()
    const current = pendingExtraction()
    await send('我不再核对库存。')
    current.resolve({ success: true, draft: { roleSummary: '整理订单' } })
    await flushUi()
    if (manual) await edit('roleSummary', '')
    const expected = manual ? '' : '整理订单'
    window.dispatchEvent(new Event('pagehide'))
    expect(JSON.parse(sessionStorage.getItem(RECEPTION_SESSION_KEY)!).intake.fields.roleSummary)
      .toEqual({ value: expected, source: manual ? 'manual' : 'advisor' })
    disposeVisit()
    const restored = await visit()
    expect(restored.messages.some(message => message.content === '我不再核对库存。')).toBe(true)
    expect(field('roleSummary').value).toBe(expected)
    const afterReload = pendingExtraction()
    await confirmRequirements()
    afterReload.resolve({ success: true, draft: { roleSummary: '不应恢复的库存任务' } })
    await flushUi()
    expect(field('roleSummary').value).toBe(expected)
  })

  it('discards an unresolved work correction when the original conversation is cleared', async () => {
    pendingExtraction()
    const store = await visit()
    await send('我每天核对库存，整理订单。')
    const request = pendingExtraction()
    await send('我不再核对库存。')
    expect(field('roleSummary').value).toBe('整理订单')
    store.clearMessages()
    await flushUi()
    expect(field('roleSummary').value).toBe('')
    request.resolve({ success: true, draft: { roleSummary: '旧会话的整理订单', sampleDesc: '旧会话样例' } })
    await flushUi()
    expect(field('roleSummary').value).toBe('')
    expect(field('sampleDesc').value).toBe('')
    expect(JSON.parse(sessionStorage.getItem(RECEPTION_SESSION_KEY) || '{}').intake).toBeUndefined()
  })

  it.each([{ isLoading: true }, { isError: true }, { publicHistoryUnverified: true }])(
    'does not import a later incomplete or unverified exchange into historical-plan confirmation: %j', async (flags) => {
      const first = pendingExtraction()
      const store = await visit()
      await send('我每天整理订单。')
      first.resolve({ success: true, draft: {} })
      await flushUi()
      store.addMessage({ id: 'corp-msg-incomplete-user', role: 'user', content: '我不再整理订单。', timestamp: 100 })
      store.addMessage({ id: 'corp-msg-incomplete-reply', role: 'assistant', content: '回复未完成或待核实', timestamp: 101, ...flags })
      await flushUi()
      const current = pendingExtraction()
      await confirmRequirements()
      current.resolve({ success: true, draft: {} })
      await flushUi()
      expect(field('roleSummary').value).toBe('我每天整理订单')
    },
  )

  it('does not resurrect a withdrawn task from an incomplete compacted conversation after reload', async () => {
    const first = pendingExtraction()
    const store = await visit()
    await send('我每天核对库存。')
    first.resolve({ success: true, draft: {} })
    await flushUi()
    const current = pendingExtraction()
    await send('我不再核对库存。')
    current.resolve({ success: true, draft: {} })
    await flushUi()
    expect(field('roleSummary').value).toBe('')
    // Use the real bounded conversation writer to omit an oversized old prefix,
    // including the withdrawal, while retaining its original incomplete marker.
    for (let index = 0; index < 25; index++) {
      const content = index < 11 ? '补充背景：' + '资料'.repeat(990) : `补充背景第${index}项`
      store.addMessage({ id: `corp-msg-context-user-${index}`, role: 'user', content, timestamp: 100 + index * 2 })
      store.addMessage({ id: `corp-msg-context-reply-${index}`, role: 'assistant', content: '补充背景已记录。', timestamp: 101 + index * 2 })
    }
    window.dispatchEvent(new Event('pagehide'))
    disposeVisit()
    const restored = await visit()
    expect(restored.messages.some(message => message.publicHistoryIncomplete)).toBe(true)
    expect(restored.messages.some(message => message.content === '我不再核对库存。')).toBe(false)
    const requests = vi.mocked(api.agentCorpIntakeFill).mock.calls.length
    pendingExtraction()
    await confirmRequirements()
    expect(field('roleSummary').value).toBe('')
    expect(api.agentCorpIntakeFill).toHaveBeenCalledTimes(requests)
  })
})
