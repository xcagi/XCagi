import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { chromium } from '@playwright/test'

// Exercise anonymous consultations and the published demo control. The browser never opens or submits the intake form.
const origin = 'https://xiu-ci.com'
const expectedHtml = await readFile(new URL('../../../solutions.html', import.meta.url), 'utf8')
const expectedAsset = expectedHtml.match(/src="([^"]*\/corp-butler\/corp-butler\.js[^"]*)"/)?.[1]
assert.ok(expectedAsset, 'solutions.html must reference the versioned widget')
const browser = await chromium.launch({ channel: 'chrome' })
try {
  const page = await browser.newPage()
  const publicChat = request => request.method() === 'POST' && new URL(request.url()).pathname.endsWith('/corp-chat')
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
    const responsePromise = page.waitForResponse(r =>
      r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith('/corp-chat'),
      { timeout: 150000 })
    const [response] = await Promise.all([responsePromise, send()])
    assert.equal(response.status(), 200, 'public chat HTTP status')
    const data = await response.json()
    assert.notEqual(data.success, false, 'public chat reported a failure')
    const text = data.content || data.message
    assert.equal(typeof text, 'string', 'missing answer')
    assert.ok(text.trim(), 'empty answer')
    const reply = page.locator('.career-advisor-message--assistant').last()
    await reply.locator('.career-advisor-typing').waitFor({ state: 'hidden' })
    return { text, reply }
  }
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
  const suggestion = page.locator('.career-advisor-suggestion')
  await suggestion.locator('a[href="/pricing.html"]').first().waitFor()
  check(await suggestion.locator('h2,h3').count() > 0 && await suggestion.locator('li').count() > 0, 'real heading and list elements in the latest advice')
  check(await reply.locator('.career-advisor-markdown strong').count() > 0 && await suggestion.locator('strong').count() > 0, 'real bold elements in both Markdown surfaces')
  check(!/^\s*(?:#{2,3}\s+|[-*]\s+)/m.test(await suggestion.innerText()), 'no visible Markdown delimiters in the latest advice')

  await page.locator('#career-advisor-input').fill('官网首页的播放演示和¥0免费体验在哪里？')
  const entries = await ask(() => page.locator('.career-advisor-form button[type=submit]').click())
  check(/¥0/.test(entries.text) && /不含企业业务模块/.test(entries.text) && /播放演示/.test(entries.text), 'free personal license and homepage video in direct answer')
  for (const surface of [entries.reply, suggestion]) {
    const free = surface.getByRole('link', { name: '免费体验个人版' })
    const demo = surface.getByRole('link', { name: '官网首页' })
    await free.waitFor()
    await demo.waitFor()
    const freeHref = new URL(await free.getAttribute('href'), origin)
    check(freeHref.pathname === '/market/account-plans' && freeHref.searchParams.get('plan') === 'saas-personal-free', 'free entry points to the actual personal plan')
    const demoHref = new URL(await demo.getAttribute('href'), origin)
    check(demoHref.pathname === '/' && demoHref.hash === '#home-workspace-preview', 'demo entry points to the actual homepage control')
    check(await surface.locator('strong').count() >= 2 && !(await surface.innerText()).includes('**'), 'bold rendered instead of raw delimiters')
  }
  // Follow the published demo link, without submitting any intake or purchase.
  const [homepage] = await Promise.all([
    page.context().waitForEvent('page'),
    suggestion.getByRole('link', { name: '官网首页' }).click(),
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
