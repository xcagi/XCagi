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
      await history.locator('#download-evidence > summary').click()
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
    '验证文件日期与 SHA-256 明细': () => publicPage(web, '/verify.html', async p => {
      const stamp = p.locator('[data-ssot="updated-stamp"]')
      await expect(stamp).toContainText('2026-10-15')
      await p.locator('#download-evidence > summary').click({ timeout: 10_000 })
      await expect(p.locator('#evidence-files li')).toHaveCount(3, { timeout: 20_000 })
      const rows = await p.locator('#evidence-files li').allTextContents()
      if (!rows.every(l => /[a-f0-9]{64}/i.test(l))) throw Error('Missing SHA-256 in a visible download record')
      await expect(p.locator('#evidence-status')).toContainText('3')
      console.log('Public verification data:', await stamp.innerText(), await p.locator('#evidence-status').innerText())
    }),
    '历史校验原件': async () => {
      const res = await plain.request.get(origin + receipt, { timeout: 20_000 })
      if (!res.ok()) throw Error('HTTP ' + res.status())
      if (sha256(await res.body()) !== expected) throw Error('Published receipt differs from the reviewed file')
    },
    '游客从旧入口浏览商品': () => publicPage(web, '/market/', async p => {
      await expect(p).toHaveURL(u => u.origin === origin && u.pathname === '/market/ai-store', { timeout: 15_000 })
      await expect(p.getByRole('heading', { name: 'AI 市场', exact: true })).toBeVisible()
      const detail = p.getByRole('article').getByRole('link', { name: '详情' }).first()
      await expect(detail).toBeVisible({ timeout: 25_000 })
      await detail.click()
      await expect(p).toHaveURL(u => u.origin === origin && /^\/market\/catalog\/[^/]+$/.test(u.pathname))
      await expect(p.getByRole('heading', { level: 1 })).toBeVisible()
      console.log('Guest reached product detail directly from the default category:', new URL(p.url()).pathname)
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
  const nextCheck = Math.floor(Date.now() / 600_000) * 600_000 + 690_000
  for (const time of [0, nextCheck, nextCheck + 180_000]) {
    await delay(Math.max(0, time - Date.now()))
    if (await inspectProduction()) { process.exitCode = 0; break }
    process.exitCode = 1
  }
} finally { await browser.close() }
