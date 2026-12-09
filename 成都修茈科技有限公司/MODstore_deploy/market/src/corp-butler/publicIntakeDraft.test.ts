import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { Window, type HTMLInputElement as HappyInput } from 'happy-dom'
import { expect, it, vi } from 'vitest'
import type { XcContactIntake } from './contactIntakeBridge'

const siteRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../../..')
const html = readFileSync(resolve(siteRoot, 'solutions.html'), 'utf8')
const intakeScript = readFileSync(resolve(siteRoot, 'contact-intake.js'), 'utf8')

it('reloads business answers with their edit ownership and reviewed workflow only in the public questionnaire', async () => {
  let draft: Record<string, unknown> | undefined
  const session = {
    read: () => draft,
    write: (value?: Record<string, unknown>) => { draft = value },
  }
  const browsers: Window[] = []
  async function open(search = '') {
    const browser = new Window({ url: 'https://official.example/solutions.html' + search })
    browsers.push(browser)
    const page = new browser.DOMParser().parseFromString(html, 'text/html')
    browser.document.body.append(browser.document.importNode(page.getElementById('enterprise-intake')!, true))
    const advisor = browser.document.createElement('div')
    advisor.id = 'xc-career-advisor'
    browser.document.body.append(advisor)
    const pageWindow = browser as unknown as { XcContactIntake?: XcContactIntake; XcAdvisorIntakeSession: typeof session }
    pageWindow.XcAdvisorIntakeSession = session
    vi.spyOn(browser, 'fetch').mockImplementation(async () => new browser.Response('{}'))
    browser.eval(intakeScript)
    browser.document.dispatchEvent(new browser.Event('DOMContentLoaded'))
    await vi.waitFor(() => expect(pageWindow.XcContactIntake).toBeDefined())
    const field = (name: string) => browser.document.querySelector<HappyInput>(`#contact-form [name="${name}"]`)!
    const edit = (name: string, value: string) => {
      field(name).value = value
      field(name).dispatchEvent(new browser.Event('input', { bubbles: true }))
    }
    return { browser, bridge: pageWindow.XcContactIntake!, field, edit }
  }
  try {
    const first = await open()
    expect(first.bridge.applyAdvisorSummary!('已确认的工作流与原始需求', 'workflow')).toBe(true)
    await first.bridge.prefillLiveAdvisorDraft!(async () => ({ industry: '零售', roleSummary: '每天盘点库存' }))
    first.edit('roleSummary', '')
    first.edit('company', '测试企业')
    first.edit('name', '仅限联系人的姓名')
    first.edit('email', 'private@example.com')
    first.field('privacyAgreed').checked = true
    first.browser.dispatchEvent(new first.browser.Event('pagehide'))
    expect(Object.keys(draft!.fields as object).sort()).toEqual(['company', 'industry', 'roleSummary'])
    expect(draft).toMatchObject({ summary: '已确认的工作流与原始需求', workflow: true })

    const signed = await open('?cs_uid=12&cs_t=signed&cs_name=support-case')
    expect(signed.field('company').value).toBe('')
    signed.edit('company', '签名工单专用')
    signed.browser.dispatchEvent(new signed.browser.Event('pagehide'))
    const second = await open()
    expect(second.field('company').value).toBe('测试企业')
    expect(second.field('email').value).toBe('')
    expect(second.field('name').value).toBe('')
    expect(second.field('privacyAgreed').checked).toBe(false)
    expect(second.field('extraNote').value).toBe('')
    expect(second.field('industry').value).toBe('零售')
    await second.bridge.prefillLiveAdvisorDraft!(async () => ({ industry: '制造', roleSummary: '不应恢复', company: '不应替换' }))
    expect(second.field('industry').value).toBe('制造')
    expect(second.field('company').value).toBe('测试企业')
    expect(second.field('roleSummary').value).toBe('')
    second.browser.dispatchEvent(new second.browser.Event('xc-advisor-intake-clear'))
    expect(second.field('company').value).toBe('')
    expect(second.field('industry').value).toBe('')
  } finally {
    await Promise.all(browsers.map(browser => browser.happyDOM.close()))
  }
})
