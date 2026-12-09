import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { chromium } from '@playwright/test'

// Exercise anonymous consultations and the published demo control. The browser never opens or submits the intake form.
const origin = new URL(process.env.PUBLIC_ADVISOR_ORIGIN || 'https://xiu-ci.com').origin
const expectedHtml = await readFile(new URL('../../../solutions.html', import.meta.url), 'utf8')
const expectedAsset = expectedHtml.match(/src="([^"]*\/corp-butler\/corp-butler\.js[^"]*)"/)?.[1]
assert.ok(expectedAsset, 'solutions.html must reference the versioned widget')
const browser = await chromium.launch({ channel: process.env.PUBLIC_ADVISOR_BROWSER || 'chrome' })
try {
  const page = await browser.newPage()
  const publicChat = request => request.method() === 'POST' && new URL(request.url()).pathname === '/api/agent/butler/corp-chat/stream'
  page.on('request', request => {
    if (publicChat(request)) console.log('Public chat request sent')
  })
  page.on('requestfailed', request => {
    if (publicChat(request)) console.log('Public chat transport', request.failure()?.errorText)
  })
  page.on('response', response => {
    if (publicChat(response.request())) console.log('Public chat HTTP', response.status())
  })
  page.on('pageerror', error => console.log('Page error', error.name))
  const failures = []
  function check(condition, label) {
    console.log((condition ? 'PASS ' : 'FAIL ') + label)
    if (!condition) failures.push(label)
  }
  await page.goto(origin + '/solutions.html', { waitUntil: 'domcontentloaded' })
  await page.locator('#career-advisor-input').waitFor({ timeout: 30000 })
  const health = await page.request.get(origin + '/api/health', { timeout: 10000 }).catch(() => null)
  if (health?.ok()) {
    const identity = await health.json().catch(() => ({}))
    console.log('Public runtime identity', JSON.stringify({ git_sha: identity.git_sha, release_id: identity.release_id }))
  }
  const actualAsset = await page.locator('script[data-xc-corp-butler-js]').getAttribute('src')
  console.log('Widget entry', actualAsset)
  check(new URL(actualAsset, origin).href === new URL(expectedAsset, origin).href, 'widget asset version')
  async function ask(send) {
    const responsePromise = page.waitForResponse(r => publicChat(r.request()), { timeout: 150000 })
    const [response] = await Promise.all([responsePromise, send()])
    assert.equal(response.status(), 200, 'public chat HTTP status')
    assert.match(response.headers()['content-type'] || '', /text\/event-stream/, 'public chat SSE response')
    // The fetch caller closes its reader after the terminal event. Chromium can then
    // discard the network body, so verify the final answer through the visitor's DOM.
    await page.locator('#career-advisor-input:enabled').waitFor({ timeout: 110000 })
    const reply = page.locator('.career-advisor-message--assistant').last()
    assert.doesNotMatch(await reply.getAttribute('class'), /career-advisor-message--error/, 'public consultation ended in error')
    const text = await reply.locator('.career-advisor-markdown').innerText()
    assert.ok(text.trim(), 'empty answer')
    return { text, reply }
  }
  // Capture rendered previews before completion. The fixed-price answers below may arrive in one frame.
  const input = page.locator('#career-advisor-input')
  const send = () => page.locator('.career-advisor-form button[type=submit]').click()
  await input.fill('我每天收到两张列名不同的 Excel 表，手工核对很慢。请举一个具体的例子，说明怎样把两张表中的同一笔记录认出来。')
  await page.evaluate(() => {
    const log = document.querySelector('.career-advisor-messages')
    const samples = { first: '', longest: 0 }
    const observer = new MutationObserver(() => {
      const body = log.querySelector('.career-advisor-message:last-child .career-advisor-streaming')
      if (!body || !body.getClientRects().length || !document.querySelector('#career-advisor-input:disabled')) return
      const text = body.textContent.trim()
      if (!/[\p{L}\p{N}]/u.test(text)) return
      if (!samples.first) samples.first = text
      samples.longest = Math.max(samples.longest, text.length)
    })
    observer.observe(log, { subtree: true, childList: true, characterData: true })
    window.finishAdvisorStreamObservation = () => { observer.disconnect(); return samples }
  })
  const ordinary = await ask(send)
  const preview = await page.evaluate(() => window.finishAdvisorStreamObservation())
  check(preview.first && ordinary.text.trim(),
    'the visitor can see an answer prefix while the reply is pending')
  check(preview.longest > preview.first.length, 'the visible pending answer grows before completion')
  await page.getByRole('button', { name: '清空咨询' }).click()
  await page.getByRole('button', { name: /了解本地部署和收费/ }).click()
  assert.equal(await page.locator('#career-advisor-input').inputValue(), '了解本地部署和收费')
  try {
    const { text: quick } = await ask(() => page.locator('.career-advisor-form button[type=submit]').click())
    check(/3[,，]?000/.test(quick) && /999/.test(quick) && /部署|本地/.test(quick), 'deployment and both purchase prices via the actual quick button')
  } catch (error) {
    check(false, 'quick consultation: ' + error.message)
    await page.reload({ waitUntil: 'domcontentloaded' })
  }
  const question = '我们用两张 Excel 对订单，请以 Markdown 三级标题和项目列表分三节回答：1. 确认输入与规则，给出避免“同一字段不同表叫法不一致”的例子；2. 说明官网 999 元起定制和 3000 元买断分别包含什么，以及 AI 用量；3. 用虚构订单 X-017 试跑，订单表 12 件、出货表 10 件，请写出样例输入与具体差额。'
  await page.locator('#career-advisor-input').fill(question)
  const { text, reply } = await ask(() => page.locator('.career-advisor-form button[type=submit]').click())
  check(/字段|列名/.test(text) && /订单/.test(text), 'input rules in the returned answer')
  for (const [term, pattern] of [
    ['customization starting price', /999/], ['permanent software price', /3[,，]?000/],
    ['acceptance terms', /验收/], ['shipment management', /出货/], ['AI metering', /AI/i],
  ]) check(pattern.test(text), term + ' in the mixed answer')
  check(!/(具体权益|买断.{0,8}定制).{0,30}(未.{0,8}确认|无法确认)/.test(text), 'no contradictory catalogue disclaimer')
  check(/试跑|试运行|演示/.test(text) && /样例|示例|虚构|样本|模拟|测试数据/.test(text), 'worked trial or demo with sample data')
  check(/X[-－]017/i.test(text) && /(?:差|少|欠|缺|剩|未出|待出|短).{0,12}(?:2|两|二)\s*件|(?:12\s*[-−－]\s*10\s*[=＝]\s*2)/.test(text), 'order X-017 reconciles to two outstanding units')
  check(await reply.locator('h2,h3').count() > 0 && await reply.locator('li').count() > 0, 'real heading and list elements in the chat bubble')
  check(!/^\s*(?:#{2,3}\s+|[-*]\s+)/m.test(await reply.innerText()), 'no visible Markdown delimiters')
  check((text.match(/“/g) || []).length === (text.match(/”/g) || []).length, 'closed Chinese quotation marks')
  check(await reply.locator('.career-advisor-markdown strong').count() > 0, 'real bold in the mixed answer')
  check(await page.locator('.career-advisor-solution-body').getByRole('button', { name: '整理业务需求' }).isVisible(),
    'the ordinary advice can be handed off from the solution panel')

  await page.locator('#career-advisor-input').fill('官网首页的播放演示和¥0免费体验在哪里？')
  const entries = await ask(() => page.locator('.career-advisor-form button[type=submit]').click())
  check(/¥0/.test(entries.text) && /个人版不能使用企业业务模块/.test(entries.text) && /不能使用任何 Mod/.test(entries.text) && /如果视频暂时打不开/.test(entries.text) && /播放演示/.test(entries.text), 'free personal license and homepage video in direct answer')
  const free = entries.reply.getByRole('link', { name: '免费体验个人版' })
  const demo = entries.reply.getByRole('link', { name: '官网首页' })
  await free.waitFor()
  await demo.waitFor()
  const freeHref = new URL(await free.getAttribute('href'), origin)
  check(freeHref.pathname === '/market/account-plans' && freeHref.searchParams.get('plan') === 'saas-personal-free', 'free entry points to the actual personal plan')
  const demoHref = new URL(await demo.getAttribute('href'), origin)
  check(demoHref.pathname === '/' && demoHref.hash === '#home-workspace-preview', 'demo entry points to the actual homepage control')
  check(await entries.reply.locator('strong').count() >= 2 && !(await entries.reply.innerText()).includes('**'), 'bold rendered instead of raw delimiters')
  // Follow the published demo link, without submitting any intake or purchase.
  const [homepage] = await Promise.all([
    page.context().waitForEvent('page'),
    demo.click(),
  ])
  await homepage.waitForLoadState('domcontentloaded')
  const play = homepage.getByRole('button', { name: '播放演示', exact: true })
  await play.waitFor({ state: 'visible', timeout: 30000 })
  await play.click()
  await homepage.locator('#home-hero-promo').waitFor({ state: 'visible' })
  await homepage.waitForFunction(() => (document.querySelector('#home-hero-promo')?.readyState ?? 0) >= 1, undefined, { timeout: 30000 })
  await homepage.close()
  check(true, 'homepage video control opens and media metadata loads')
  assert.deepEqual(failures, [])
} finally {
  await browser.close()
}
