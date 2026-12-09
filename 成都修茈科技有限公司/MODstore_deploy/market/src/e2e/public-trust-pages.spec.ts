import { test, expect } from '@playwright/test'
import type { Page } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

// Serve the proposed corporate pages in a fresh browser context. Only the
// published JSON requests have fixtures, so the page runs its actual scripts.
const site = join(process.cwd(), '../..')
const origin = 'https://public-trust.test'
const files: Record<string, string> = {
  '/': 'index.html',
  '/verify.html': 'verify.html',
  '/download': 'download.html',
  '/download/releases': 'download-releases.html',
  '/release-data.js': 'release-data.js',
  '/main.js': 'main.js',
  '/partials/loader.js': 'partials/loader.js',
  '/partials/navigation.css': 'partials/navigation.css',
  '/assets/site-v2.css': 'assets/site-v2.css',
  '/styles.css': 'styles.css',
}

async function serve(page: Page) {
  let evidenceAvailable = false
  await page.route('**/*', async route => {
    const url = new URL(route.request().url())
    if (url.origin !== origin) return route.abort()
    if (/^\/capabilities\/assets\/evidence\/desktop-public-download-[\d.]+\.json$/.test(url.pathname) && evidenceAvailable) {
      return route.fulfill({ body: readFileSync(join(site, url.pathname.slice(1))), contentType: 'application/json' })
    }
    if (url.pathname.endsWith('.json')) return route.fulfill({ status: 503, body: 'unavailable' })
    const file = files[url.pathname]
    if (!file) return route.fulfill({ status: 404 })
    const type = file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html'
    try {
      await route.fulfill({ body: readFileSync(join(site, file)), contentType: type + '; charset=utf-8' })
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
      await route.fulfill({ status: 404 })
    }
  })
  return { restoreEvidence() { evidenceAvailable = true } }
}

test.use({ channel: 'chrome' })

test.describe('anonymous first visit without scripts', () => {
  test.use({ javaScriptEnabled: false })
  for (const width of [390, 1440]) {
    test('reads the public records at ' + width + 'px', async ({ page }) => {
      await page.setViewportSize({ width, height: 900 })
      await serve(page)
      await page.goto(origin + '/verify.html', { waitUntil: 'commit' })
      await expect(page.locator('#verified-history')).toContainText('18/18', { timeout: 3000 })
      await expect(page.locator('#verified-history')).toContainText('28/28')
      await page.goto(origin + '/download/releases', { waitUntil: 'commit' })
      await expect(page.locator('#release-history .version-number').first()).toBeVisible({ timeout: 3000 })
      await expect(page.locator('#release-history')).toContainText('v1.0.0.7')
      await expect(page.locator('#release-history')).toContainText('v1.0.0.8')
      await page.goto(origin + '/download', { waitUntil: 'commit' })
      await expect(page.locator('#download-list')).toContainText('Apple Silicon', { timeout: 3000 })
      await expect(page.locator('main a[href="/market/ai-store"]')).toBeVisible()
    })
  }
})

test('keeps the evidence and historical timeline usable during an outage', async ({ page }) => {
  const service = await serve(page)
  await page.goto(origin + '/verify.html')
  await expect(page.locator('[data-ssot="updated-stamp"]')).toContainText('2026-10-15')
  await expect(page.locator('#evidence-status')).toBeEmpty()
  await page.locator('#download-evidence > summary').click()
  await expect(page.locator('#retry-evidence')).toBeVisible()
  await expect(page.locator('#evidence-status')).toContainText('暂时无法读取')
  await expect(page.locator('#verified-history')).toContainText('18/18')
  service.restoreEvidence()
  await page.locator('#retry-evidence').click()
  await expect(page.locator('#evidence-files li')).toHaveCount(3)
  await expect(page.locator('#evidence-files li').first()).toContainText('字节')
  await expect(page.locator('#evidence-files code').first()).toHaveText(/^[a-f0-9]{64}$/)
  await expect(page.locator('#retry-evidence')).toBeHidden()
  await page.goto(origin + '/download/releases')
  await expect(page.locator('#history-summary')).toContainText('暂时无法刷新')
  await expect(page.locator('#release-history')).toContainText('v1.0.0.7')
  await page.goto(origin + '/download')
  await expect(page.locator('#version')).toContainText('暂不可用')
  await expect(page.locator('#download-list a[download]')).toHaveCount(0)
})

for (const width of [390, 1440]) {
  test('homepage returns to the exact top on one click at ' + width + 'px', async ({ page }) => {
    await page.setViewportSize({ width, height: 800 })
    await serve(page)
    await page.goto(origin + '/')
    const button = page.locator('#back-to-top')
    for (let attempt = 0; attempt < 2; attempt++) {
      await page.evaluate(() => {
        window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' })
      })
      await expect(button).toHaveClass(/visible/)
      expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(420)
      // Inspect the result in the same event turn: no animation or second click.
      const offset = await button.evaluate((node: HTMLButtonElement) => {
        node.click()
        return window.scrollY
      })
      expect(offset).toBe(0)
      await expect(button).not.toHaveClass(/visible/)
      await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0)
    }
  })
}
