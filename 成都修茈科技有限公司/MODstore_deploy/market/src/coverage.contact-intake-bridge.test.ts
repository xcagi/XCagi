import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { Window, type HTMLInputElement as HappyInput, type HTMLSelectElement as HappySelect } from 'happy-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  applyDraftSafe,
  describeDraftFields,
  getBridge,
  inferEarliestIncompleteStep,
  isContactPage,
  runContactAiAssistFill,
  scrollToIntake,
  waitForBridge,
  type ContactIntakeState,
  type XcContactIntake,
} from './corp-butler/contactIntakeBridge'

function fullState(overrides: Partial<ContactIntakeState> = {}): ContactIntakeState {
  return {
    userRole: '负责人',
    industry: '制造',
    roleSummary: '负责交付',
    primaryGoal: '减少重复沟通',
    directions: ['自动化'],
    manualSteps: '收集需求后人工分派',
    painGoals: '重复确认',
    sampleDesc: '样例',
    name: '张三',
    phone: '13800000000',
    email: 'demo@example.com',
    company: '修茈',
    timeline: '一个月',
    budget: '10万',
    needIntegration: '需要',
    integrationNote: 'ERP',
    extraNote: '尽快',
    ...overrides,
  }
}

function makeBridge(overrides: Partial<XcContactIntake> = {}): XcContactIntake {
  return {
    getState: vi.fn(() => fullState()),
    goToStep: vi.fn(),
    applyDraft: vi.fn(),
    highlightField: vi.fn(),
    validateCurrentStep: vi.fn(() => true),
    buildMessage: vi.fn(() => 'message'),
    isSubmitted: vi.fn(() => false),
    getCurrentStepId: vi.fn(() => 'profile'),
    stepIds: vi.fn(() => ['profile', 'problem', 'workflow', 'contact', 'plan', 'review']),
    ...overrides,
  }
}

afterEach(() => {
  delete window.XcContactIntake
  document.body.innerHTML = ''
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('contact intake bridge coverage', () => {
  it('detects contact page URLs and validates the bridge shape', () => {
    expect(isContactPage('/contact')).toBe(true)
    expect(isContactPage('/contact.html')).toBe(true)
    expect(isContactPage('/contact/')).toBe(true)
    expect(isContactPage('/about')).toBe(false)

    expect(getBridge()).toBeNull()
    window.XcContactIntake = { getState: vi.fn() } as unknown as XcContactIntake
    expect(getBridge()).toBeNull()

    const bridge = makeBridge()
    window.XcContactIntake = bridge
    expect(getBridge()).toBe(bridge)
  })

  it('infers the earliest incomplete step across the intake state', () => {
    expect(inferEarliestIncompleteStep(fullState({ userRole: '' }))).toBe('profile')
    expect(inferEarliestIncompleteStep(fullState({ roleSummary: '   ' }))).toBe('profile')
    expect(inferEarliestIncompleteStep(fullState({ primaryGoal: '' }))).toBe('problem')
    expect(inferEarliestIncompleteStep(fullState({ manualSteps: '' }))).toBe('workflow')
    expect(inferEarliestIncompleteStep(fullState({ painGoals: '' }))).toBe('workflow')
    expect(inferEarliestIncompleteStep(fullState({ name: '' }))).toBe('contact')
    expect(inferEarliestIncompleteStep(fullState({ email: '' }))).toBe('contact')
    expect(inferEarliestIncompleteStep(fullState({ timeline: '' }))).toBe('plan')
    expect(inferEarliestIncompleteStep(fullState({ needIntegration: '' }))).toBe('plan')
    expect(inferEarliestIncompleteStep(fullState())).toBe('review')
  })

  it('applies drafts safely and scrolls to the form', () => {
    document.body.innerHTML = '<section class="contact-intake-section"></section>'
    const scrollIntoView = vi.fn()
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      value: scrollIntoView,
      configurable: true,
    })
    const bridge = makeBridge({
      getState: vi.fn(() => fullState({ primaryGoal: '', manualSteps: '' })),
    })
    window.XcContactIntake = bridge

    expect(applyDraftSafe({ primaryGoal: '降本' })).toBe(true)
    expect(bridge.applyDraft).toHaveBeenCalledWith({ primaryGoal: '降本' })
    expect(bridge.goToStep).toHaveBeenCalledWith('workflow')
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth', block: 'start' })

    vi.mocked(bridge.isSubmitted).mockReturnValue(true)
    expect(applyDraftSafe({ name: '李四' })).toBe(false)
    delete window.XcContactIntake
    expect(applyDraftSafe({ name: '王五' })).toBe(false)
  })

  it('waits for the bridge and times out when it never appears', async () => {
    vi.useFakeTimers()
    const bridge = makeBridge()
    const pending = waitForBridge(400)
    window.setTimeout(() => {
      window.XcContactIntake = bridge
    }, 160)

    await vi.advanceTimersByTimeAsync(240)
    await expect(pending).resolves.toBe(bridge)

    delete window.XcContactIntake
    const missing = waitForBridge(160)
    await vi.advanceTimersByTimeAsync(240)
    await expect(missing).resolves.toBeNull()
  })

  it('runs contact AI assist fill through all user-facing branches', async () => {
    document.body.innerHTML = '<section class="contact-intake-section"></section>'
    const scrollIntoView = vi.fn()
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      value: scrollIntoView,
      configurable: true,
    })

    vi.useFakeTimers()
    const missing = runContactAiAssistFill('修茈', 'CRM')
    await vi.advanceTimersByTimeAsync(8080)
    await expect(missing).resolves.toEqual({
      ok: false,
      message: '问卷尚未就绪，请刷新页面后重试。',
    })
    expect(scrollIntoView).toHaveBeenCalled()
    vi.useRealTimers()

    window.XcContactIntake = makeBridge({ isSubmitted: vi.fn(() => true) })
    await expect(runContactAiAssistFill('修茈', 'CRM')).resolves.toEqual({
      ok: false,
      message: '您已提交过需求问卷，如需修改请通过电话或邮件联系我们。',
    })

    window.XcContactIntake = makeBridge()
    await expect(runContactAiAssistFill('修茈', 'CRM')).resolves.toEqual({
      ok: false,
      message: '预填功能未加载，请强制刷新页面（Cmd+Shift+R）后重试。',
    })

    const runAiAssistFill = vi.fn(async () => ({ ok: true, message: '已预填' }))
    window.XcContactIntake = makeBridge({ runAiAssistFill })
    await expect(runContactAiAssistFill(' ', 'CRM')).resolves.toEqual({
      ok: false,
      message: '请填写公司名称和系统 / 业务类型。',
    })
    await expect(runContactAiAssistFill(' 修茈 ', ' CRM ')).resolves.toEqual({
      ok: true,
      message: '已预填',
    })
    expect(runAiAssistFill).toHaveBeenCalledWith({ company: '修茈', system: 'CRM' })
  })

  it('describes filled draft fields and exposes direct scroll helper', () => {
    document.body.innerHTML = '<section class="contact-intake-section"></section>'
    const scrollIntoView = vi.fn()
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      value: scrollIntoView,
      configurable: true,
    })

    expect(
      describeDraftFields({
        userRole: '老板',
        directions: ['自动派单'],
        email: 'x@example.com',
        budget: ' ',
        extraNote: '',
      }),
    ).toEqual(['岗位角色', '期望方向', '邮箱'])

    scrollToIntake()
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth', block: 'start' })
  })
})

it('binds the published callback form through its single intake script and displays its receipt', async () => {
  const siteRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')
  const browser = new Window({ url: 'https://official.example/solutions.html' })
  try {
    const html = readFileSync(resolve(siteRoot, 'solutions.html'), 'utf8')
    const page = new browser.DOMParser().parseFromString(html, 'text/html')
    const scripts = Array.from(page.querySelectorAll('script[src]'), tag =>
      new URL(tag.getAttribute('src')!, browser.location.href).pathname,
    ).filter(path => /\/(contact-intake|quick-contact)\.js$/.test(path))
    expect(scripts).toEqual(['/contact-intake.js'])
    const panel = page.getElementById('quick-inquiry-panel')!
    browser.document.body.append(browser.document.importNode(panel, true))
    const form = browser.document.querySelector('form')!
    const field = form.querySelector('textarea[name="message"]')!
    const note = browser.document.getElementById('quick-contact-draft-note')!
    expect(field.getAttribute('aria-describedby')).toBe(note.id)
    expect(note.textContent).toContain('可修改或清空')
    const submit = form.querySelector('button')!
    const receipt = browser.document.getElementById('quick-contact-success')!
    expect(submit.disabled).toBe(true)
    expect(receipt.hasAttribute('hidden')).toBe(true)

    const post = vi.spyOn(browser, 'fetch').mockResolvedValue(
      new browser.Response(JSON.stringify({ ok: true, id: 17, audit_code: 'XC-000017' })),
    )
    browser.document.cookie = 'csrf_token=callback-test'
    browser.eval(readFileSync(resolve(siteRoot, '.' + scripts[0]), 'utf8'))
    browser.document.dispatchEvent(new browser.Event('DOMContentLoaded'))
    expect(submit.disabled).toBe(false)
    form.querySelector('input[name="name"]')!.setAttribute('value', 'Callback test')
    form.querySelector('input[name="email"]')!.setAttribute('value', 'callback@example.com')
    form.querySelector('textarea')!.value = 'Request a callback'
    const send = () => form.dispatchEvent(new browser.Event('submit', { bubbles: true, cancelable: true }))
    send()
    expect(submit.disabled).toBe(false)
    expect(post).not.toHaveBeenCalled()

    const consent = Array.from(form.querySelectorAll('input')).find(input => input.type === 'checkbox')!
    expect(consent.checked).toBe(false)
    consent.click()
    send()
    await vi.waitFor(() => expect(receipt.hasAttribute('hidden')).toBe(false))
    expect(post).toHaveBeenCalledTimes(1)
    const [url, request] = post.mock.calls[0]
    expect(url).toBe('/api/public/contact')
    expect(request?.method).toBe('POST')
    expect(JSON.parse(String(request?.body))).toMatchObject({
      email: 'callback@example.com', privacy_agreed: true, source: 'solutions',
    })
    expect(form.hidden).toBe(true)
    expect(receipt.textContent).toContain('XC-000017')
  } finally {
    await browser.happyDOM.close()
  }
})

it('passes the full reviewed plan through the published questionnaire and preserves manual edits', async () => {
  const siteRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')
  const browser = new Window({ url: 'https://official.example/solutions.html' })
  try {
    const html = readFileSync(resolve(siteRoot, 'solutions.html'), 'utf8')
    const page = new browser.DOMParser().parseFromString(html, 'text/html')
    browser.document.body.append(browser.document.importNode(page.getElementById('enterprise-intake')!, true))
    const request = vi.spyOn(browser, 'fetch').mockResolvedValue(new browser.Response('{}'))
    browser.eval(readFileSync(resolve(siteRoot, 'contact-intake.js'), 'utf8'))
    browser.document.dispatchEvent(new browser.Event('DOMContentLoaded'))
    const pageWindow = browser as unknown as { XcContactIntake?: XcContactIntake }
    await vi.waitFor(() => expect(pageWindow.XcContactIntake).toBeDefined())
    const bridge = pageWindow.XcContactIntake!
    const plan = '核'.repeat(23988) + '🙂价格边界与试跑演示。'
    expect(Array.from(plan).length).toBeLessThanOrEqual(24000)
    expect(bridge.applyAdvisorSummary?.('核'.repeat(24001))).toBe(false)
    const note = browser.document.querySelector('textarea[name="extraNote"]')! as unknown as HTMLTextAreaElement
    expect(bridge.applyAdvisorSummary?.(plan)).toBe(true)
    expect(note.value).toBe(plan)
    expect(bridge.buildMessage()).toContain(plan)
    note.value = '我核对后修改的说明'
    expect(bridge.applyAdvisorSummary?.(plan)).toBe(false)
    expect(note.value).toBe('我核对后修改的说明')
    expect(request.mock.calls.every(([url]) => String(url) === '/api/health')).toBe(true)
  } finally {
    await browser.happyDOM.close()
  }
})

it('fills an unconfirmed live advisor draft, accepts factual revisions and protects manual edits', async () => {
  const siteRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')
  const browser = new Window({ url: 'https://official.example/solutions.html' })
  try {
    const page = new browser.DOMParser().parseFromString(readFileSync(resolve(siteRoot, 'solutions.html'), 'utf8'), 'text/html')
    browser.document.body.append(browser.document.importNode(page.getElementById('enterprise-intake')!, true))
    vi.spyOn(browser, 'fetch').mockImplementation(async () => new browser.Response('{}'))
    browser.document.cookie = 'csrf_token=live-intake'
    browser.eval(readFileSync(resolve(siteRoot, 'contact-intake.js'), 'utf8'))
    browser.document.dispatchEvent(new browser.Event('DOMContentLoaded'))
    const pageWindow = browser as unknown as { XcContactIntake?: XcContactIntake }
    await vi.waitFor(() => expect(pageWindow.XcContactIntake).toBeDefined())
    const bridge = pageWindow.XcContactIntake!
    const form = browser.document.querySelector('form')!
    const industry = form.querySelector<HappyInput>('[name="industry"]')!
    const role = form.querySelector<HappyInput>('[name="roleSummary"]')!
    await bridge.prefillLiveAdvisorDraft!(async () => ({ industry: '电商', roleSummary: '每天核对订单', name: '不可填写' }))
    expect(industry.value).toBe('电商')
    expect(role.value).toBe('每天核对订单')
    expect(form.querySelector<HappyInput>('[name="name"]')!.value).toBe('')
    await bridge.prefillLiveAdvisorDraft!(async () => ({ industry: '食品制造', roleSummary: '每天核对出货单' }))
    expect(industry.value).toBe('食品制造')
    expect(role.value).toBe('每天核对出货单')
    role.value = ''
    role.dispatchEvent(new browser.Event('input', { bubbles: true }))
    let resolveOld!: (draft: Partial<ContactIntakeState>) => void
    const old = bridge.prefillLiveAdvisorDraft!(() => new Promise(resolve => { resolveOld = resolve }))
    await bridge.prefillLiveAdvisorDraft!(async () => ({ industry: '仓储', roleSummary: '不应覆盖清空操作' }))
    resolveOld({ industry: '过期回复', roleSummary: '不应覆盖' })
    await old
    expect(industry.value).toBe('仓储')
    expect(role.value).toBe('')
    expect(form.querySelector<HappyInput>('[name="extraNote"]')!.value).toBe('')
    expect(bridge.getAdvisorManualFacts?.()).toEqual({ roleSummary: '' })
    for (const [key, value] of Object.entries({
      industry: '食品仓储', name: '测试员', phone: '12345', email: 'test@example.com', extraNote: '原始方案',
    })) {
      const input = form.querySelector<HappyInput>(`[name="${key}"]`)!
      input.value = value
      input.dispatchEvent(new browser.Event('input', { bubbles: true }))
    }
    const direction = form.querySelector<HappyInput>('[name="direction"]')!
    direction.checked = true
    direction.dispatchEvent(new browser.Event('change', { bubbles: true }))
    const privacy = form.querySelector<HappyInput>('[name="privacyAgreed"]')!
    privacy.checked = true
    privacy.dispatchEvent(new browser.Event('change', { bubbles: true }))
    expect(bridge.getAdvisorManualFacts?.()).toEqual({
      roleSummary: '', industry: '食品仓储', directions: [direction.value],
    })
  } finally {
    await browser.happyDOM.close()
  }
})

it('preserves the advisor-owned workflow and posts customer notes separately', async () => {
  const siteRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')
  const browser = new Window({ url: 'https://official.example/solutions.html' })
  try {
    const page = new browser.DOMParser().parseFromString(readFileSync(resolve(siteRoot, 'solutions.html'), 'utf8'), 'text/html')
    browser.document.body.append(browser.document.importNode(page.getElementById('enterprise-intake')!, true))
    const post = vi.spyOn(browser, 'fetch').mockImplementation(async (url) => new browser.Response(
      JSON.stringify(String(url) === '/api/public/contact' ? { ok: true, audit_code: 'XC-000017' } : {}),
    ))
    browser.document.cookie = 'csrf_token=workflow-intake'
    browser.eval(readFileSync(resolve(siteRoot, 'contact-intake.js'), 'utf8'))
    browser.document.dispatchEvent(new browser.Event('DOMContentLoaded'))
    const pageWindow = browser as unknown as { XcContactIntake?: XcContactIntake }
    await vi.waitFor(() => expect(pageWindow.XcContactIntake).toBeDefined())
    const bridge = pageWindow.XcContactIntake!
    const original = '按订单号核对订单和回款'
    const edit = '对账差额交给会计复核'
    const form = browser.document.querySelector('form')!
    const extraNote = form.querySelector<HappyInput>('[name="extraNote"]')!
    extraNote.value = '已有客户补充说明'
    expect(bridge.applyAdvisorSummary?.(original, 'workflow')).toBe(true)
    expect(extraNote.value).toBe('已有客户补充说明')
    const industry = form.querySelector<HappyInput>('[name="industry"]')!
    const roleSummary = form.querySelector<HappyInput>('[name="roleSummary"]')!
    await bridge.prefillAdvisorDraft!(async () => ({ industry: '电商', roleSummary: '每天人工核对订单与回款' }))
    expect(industry.value).toBe('电商')
    expect(roleSummary.value).toBe('每天人工核对订单与回款')
    expect(browser.document.getElementById('advisor-intake-notice')?.textContent).toContain('已预填 2 项')
    // The extraction model may return the industry and explicit business pains but omit the required summary.
    roleSummary.value = ''
    expect(bridge.applyAdvisorSummary?.(original, 'workflow')).toBe(true)
    await bridge.prefillAdvisorDraft!(async () => ({ industry: '制造业' }))
    expect(roleSummary.value).toBe('') // Industry alone is not a description of the customer's actual work.
    const pains = '出货单 Excel、库存核对、月底考勤'
    expect(bridge.applyAdvisorSummary?.(original, 'workflow')).toBe(true)
    await bridge.prefillAdvisorDraft!(async () => ({ roleSummary: '跟单', painGoals: pains }))
    expect(roleSummary.value).toBe(`主要关注：${pains}`)
    expect(form.querySelector<HappyInput>('[name="painGoals"]')!.value).toBe(pains)
    roleSummary.value = ''
    form.querySelector<HappyInput>('[name="painGoals"]')!.value = ''
    expect(bridge.applyAdvisorSummary?.(original, 'workflow')).toBe(true)
    await bridge.prefillAdvisorDraft!(async () => ({ manualSteps: '整理出货单 Excel、核对库存', painGoals: '月底考勤统计耗时' }))
    expect(roleSummary.value).toBe('日常工作：整理出货单 Excel、核对库存；主要关注：月底考勤统计耗时')
    form.querySelector<HappyInput>('[name="manualSteps"]')!.value = ''
    form.querySelector<HappyInput>('[name="painGoals"]')!.value = ''
    expect(bridge.applyAdvisorSummary?.(original, 'workflow')).toBe(true)
    industry.value = '手动修订的行业'
    roleSummary.value = ''
    let resolveDraft!: (draft: Partial<ContactIntakeState>) => void
    const pending = bridge.prefillAdvisorDraft!(() => new Promise(resolve => { resolveDraft = resolve }))
    expect(browser.document.getElementById('advisor-intake-notice')?.textContent).toContain('正在根据')
    roleSummary.value = '客户亲自填写'
    roleSummary.dispatchEvent(new browser.Event('input', { bubbles: true }))
    resolveDraft({ industry: '电商', manualSteps: '每天人工核对订单与回款', name: '不能自动填写', extraNote: '不能覆盖原始需求' })
    await pending
    expect(industry.value).toBe('手动修订的行业')
    expect(roleSummary.value).toBe('客户亲自填写')
    expect(form.querySelector<HappyInput>('[name="manualSteps"]')!.value).toBe('每天人工核对订单与回款')
    expect(form.querySelector<HappyInput>('[name="name"]')!.value).toBe('')
    expect(extraNote.value).toBe('已有客户补充说明')
    expect(browser.document.getElementById('advisor-intake-notice')?.textContent).toContain('已预填 1 项')
    for (const name of ['userRole', 'primaryGoal', 'desktopOs']) form.querySelector<HappyInput>(`input[name="${name}"]`)!.checked = true
    for (const [name, value] of Object.entries({
      roleSummary: '每周财务核对', manualSteps: '手工比对订单号', painGoals: '客户回款漏记', name: '会计',
      email: 'workflow@example.test', extraNote: edit,
    })) form.querySelector<HappyInput>(`[name="${name}"]`)!.value = value
    for (const name of ['timeline', 'needIntegration']) {
      const field = form.querySelector<HappySelect>(`select[name="${name}"]`)!
      field.value = name === 'needIntegration' ? 'no' : field.options[1].value
    }
    form.querySelector<HappyInput>('[name="privacyAgreed"]')!.checked = true
    bridge.goToStep('review')
    form.dispatchEvent(new browser.Event('submit', { bubbles: true, cancelable: true }))
    await vi.waitFor(() => expect(post.mock.calls.some(([url]) => String(url) === '/api/public/contact')).toBe(true))
    const [, request] = post.mock.calls.find(([url]) => String(url) === '/api/public/contact')!
    const payload = JSON.parse(String(request?.body))
    expect(payload.message).toBe(original)
    expect(payload.questionnaire).toContain(edit)
    expect(payload.questionnaire).toContain('客户回款漏记')
    expect(payload.questionnaire).toContain('workflow@example.test')
    expect(payload).toMatchObject({ source: 'solutions', privacy_agreed: true })
  } finally {
    await browser.happyDOM.close()
  }
})
