import { chromium, expect } from '@playwright/test'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { setTimeout as delay } from 'node:timers/promises'

const origin = 'https://xiu-ci.com'
const receipt = '/capabilities/assets/evidence/desktop-public-download-1.0.0.6.json'
const browser = await chromium.launch({ channel: 'chrome' })
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex')
const expected = sha256(await readFile('../..' + receipt))
async function publicPage(context, url, inspect) {
  const page = await context.newPage()
  if (url === '/market/') page.on('response', response => { const u = new URL(response.url()); if (u.origin === origin && u.pathname.startsWith('/api/market/')) console.log('Guest catalog request:', response.status(), u.pathname + u.search) })
  try {
    const response = await page.goto(origin + url, { waitUntil: 'domcontentloaded', timeout: 20_000 })
    if (!response?.ok()) throw Error('HTTP ' + (response?.status() ?? 'no response'))
    await inspect(page)
  } finally { await page.close() }
}

async function inspectProduction() {
  const plain = await browser.newContext({ javaScriptEnabled: false, extraHTTPHeaders: { 'Cache-Control': 'no-cache' } })
  const web = await browser.newContext()
  const checks = {
    '验证中心首屏': () => publicPage(plain, '/verify.html', async p => {
      const history = p.locator('#verified-history')
      await expect(history).toContainText('18/18')
      await expect(history).toContainText('28/28')
      await expect(history.locator('a[href="' + receipt + '"]')).toBeVisible()
    }),
    '下载页首屏': () => publicPage(plain, '/download', async p => {
      await expect(p.locator('#download-list')).toContainText('Apple Silicon')
      await expect(p.locator('#download-archive a')).toHaveAttribute('href', '/verify.html#verified-history')
      await expect(p.locator('main a[href="/market/ai-store"]')).toBeVisible()
    }),
    '版本历史首屏': () => publicPage(plain, '/download/releases', async p => {
      const versions = p.locator('#release-history .version-number')
      await expect(versions.first()).toBeVisible()
      console.log('Visible version records:', await versions.count())
      await expect(p.locator('#release-history')).toContainText('v1.0.0.8')
    }),
    '下载页实时清单': () => publicPage(web, '/download', async p => {
      const version = p.locator('#version')
      await expect(version).toContainText('发布清单版本', { timeout: 28_000 })
      const links = await p.locator('#download-list a[download]').evaluateAll(nodes => nodes.map(a => ({ href: a.href, name: a.download })))
      console.log('Download manifest:', await version.innerText(), 'desktop links:', links.length)
      const statuses = await Promise.all(links.map(async a => {
        const url = new URL(a.href)
        if (url.origin !== origin) return [a.name, 'external download domain']
        try { const res = await web.request.head(a.href, { timeout: 12_000 }); return [a.name, res.status()] }
        catch { return [a.name, 'HEAD unavailable'] }
      }))
      console.log('Public installer HEAD responses:', JSON.stringify(statuses))
    }),
    '最新验证资料': () => publicPage(web, '/verify.html', async p => {
      const stamp = p.locator('[data-ssot="updated-stamp"]')
      await expect(stamp).toContainText(/验证资料更新于|已读取公开验证资料/, { timeout: 16_000 })
      console.log('Verification data:', await stamp.innerText())
    }),
    '历史校验原件': async () => {
      const res = await plain.request.get(origin + receipt, { timeout: 20_000 })
      if (!res.ok()) throw Error('HTTP ' + res.status())
      if (sha256(await res.body()) !== expected) throw Error('Published receipt differs from the reviewed file')
    },
    '游客从旧入口浏览商品': () => publicPage(web, '/market/', async p => {
      await expect(p).toHaveURL(u => u.origin === origin && u.pathname === '/market/ai-store', { timeout: 15_000 })
      await expect(p.getByRole('heading', { name: 'AI 市场', exact: true })).toBeVisible()
      const category = p.getByRole('navigation', { name: '员工分类', exact: true })
      await expect(category).toBeVisible({ timeout: 12_000 })
      console.log('Initial section:', (await p.locator('main').first().innerText().catch(() => '')).slice(-950).replace(/\s+/g,' '))
      for (const query of ['?collection=host_foundation&artifact=employee_pack&material_category=ai_employee', '?artifact=employee_pack&material_category=ai_employee', '']) {
        try {
          const response = await web.request.get(origin + '/api/market/catalog' + query, { timeout: 15_000 })
          const type = response.headers()['content-type'] || ''
          console.log('Public catalog status:', query || '(unfiltered)', response.status(), type)
          if (response.ok() && type.includes('json')) {
            const data = await response.json()
            console.log('Public catalog count:', data.total ?? null, 'rows:', data.items?.length ?? null)
          }
        } catch (e) { console.log('Public catalog request:', e.message.split('\n')[0]) }
      }
      await category.getByRole('button', { name: '全部员工' }).click()
      const detail = p.getByRole('article').getByRole('link', { name: '详情' }).first()
      try { await expect(detail).toBeVisible({ timeout: 25_000 }) }
      catch (error) { console.log('All employees section:', (await p.locator('main').first().innerText().catch(() => '')).slice(-950).replace(/\s+/g,' ')); throw error }
      await detail.click()
      await expect(p).toHaveURL(u => u.origin === origin && /^\/market\/catalog\/[^/]+$/.test(u.pathname))
      await expect(p.getByRole('heading', { level: 1 })).toBeVisible()
    }),
  }
  try {
    const names = Object.keys(checks)
    const results = await Promise.allSettled(names.map(name => checks[name]()))
    for (const [i, r] of results.entries()) {
      const errmsg = String(r.reason?.message || '').split('\n').filter(Boolean).slice(0, 3).join(' ').slice(0, 330)
      console.log(new Date().toISOString(), names[i], r.status === 'fulfilled' ? 'PASS' : 'FAIL ' + errmsg)
    }
    return results.every(result => result.status === 'fulfilled')
  } finally { await plain.close(); await web.close() }
}
try {
  for (const time of [0]) {
    await delay(Math.max(0, time - Date.now()))
    if (await inspectProduction()) { process.exitCode = 0; break }
    process.exitCode = 1
  }
} finally { await browser.close() }
