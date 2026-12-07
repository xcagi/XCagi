import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { chromium } from '@playwright/test'

// Exercise two anonymous consultations. The browser never opens or submits the intake form.
const origin = 'https://xiu-ci.com'
const expectedHtml = await readFile(new URL('../../../solutions.html', import.meta.url), 'utf8')
const expectedAsset = expectedHtml.match(/src="([^"]*\/corp-butler\/corp-butler\.js[^"]*)"/)?.[1]
assert.ok(expectedAsset, 'solutions.html must reference the versioned widget')
const browser = await chromium.launch({ channel: 'chrome' })
try {
  const page = await browser.newPage()
  const publicChat = request => request.method() === 'POST' && new URL(request.url()).pathname.endsWith('/corp-chat')
  page.on('request', request => {
    if (request.method() === 'POST') console.log('POST path', new URL(request.url()).pathname)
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
  const direct = await page.request.post(origin + '/api/agent/butler/corp-chat', {
    data: { page_id: 'solutions', messages: [{ role: 'user', content: '了解本地部署和收费' }] },
    timeout: 30000,
  }).catch(() => null)
  const directBody = await direct?.json().catch(() => ({}))
  const directText = directBody?.content || directBody?.message || ''
  console.log('Direct anonymous pricing check', JSON.stringify({ status: direct?.status(), both_prices: /3[,，]?000/.test(directText) && /999/.test(directText) }))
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
    console.log('Composer after first failure', JSON.stringify({ disabled: await page.locator('.career-advisor-form button[type=submit]').isDisabled(), errorBubbles: await page.locator('.career-advisor-message--error').count(), chatRows: await page.locator('.career-advisor-message').count() }))
    check(false, 'quick consultation: ' + error.message)
    await page.reload({ waitUntil: 'domcontentloaded' })
  }
  const question = '我们用两张 Excel 对订单，请以 Markdown 三级标题和项目列表分三节回答：1. 确认输入与规则，给出避免“同一字段不同表叫法不一致”的例子；2. 说明官网 999 元起定制和 3000 元买断分别包含什么，以及 AI 用量；3. 用虚构订单 X-017 试跑，订单表 12 件、出货表 10 件，请写出样例输入与具体差额。'
  await page.locator('#career-advisor-input').fill(question)
  const { text, reply } = await ask(() => page.locator('.career-advisor-form button[type=submit]').click())
  check(/字段|列名/.test(text) && /订单/.test(text), 'input rules in the returned answer')
  check(/999/.test(text) && /3[,，]?000/.test(text) && /验收/.test(text) && /出货/.test(text) && /AI/i.test(text), 'published terms and scope in the returned answer')
  check(!/(具体权益|买断.{0,8}定制).{0,30}(未.{0,8}确认|无法确认)/.test(text), 'no contradictory catalogue disclaimer')
  check(/试跑|试运行|演示/.test(text) && /样例|示例|虚构|样本|模拟|测试数据/.test(text), 'worked trial or demo with sample data')
  check(/X[-－]017/i.test(text) && /(?:差|少|欠|缺|剩|未出|待出|短).{0,12}(?:2|两|二)\s*件|(?:12\s*[-−－]\s*10\s*[=＝]\s*2)/.test(text), 'order X-017 reconciles to two outstanding units')
  check(await reply.locator('h2,h3').count() > 0 && await reply.locator('li').count() > 0, 'real heading and list elements in the chat bubble')
  check(!/^\s*(?:#{2,3}\s+|[-*]\s+)/m.test(await reply.innerText()), 'no visible Markdown delimiters')
  check((text.match(/“/g) || []).length === (text.match(/”/g) || []).length, 'closed Chinese quotation marks')
  assert.deepEqual(failures, [])
} finally {
  await browser.close()
}
