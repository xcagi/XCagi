import { test, expect, type Page } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { deferred, installStartupReadinessMocks } from './startup-readiness-fixture'
import { isFullStack } from './helpers'

async function checkSettingsScroll(page: Page) {
  const scroll = page.locator('#view-settings .settings-page__scroll')
  await expect(scroll).toBeVisible()
  // Expand real Settings sections, without injecting artificial page height.
  await scroll.locator('details').evaluateAll(nodes => nodes.forEach(node => { node.setAttribute('open', '') }))
  await expect.poll(() => scroll.evaluate(node => node.scrollHeight - node.clientHeight)).toBeGreaterThan(100)
  const top = await page.locator('.top-bar').boundingBox()
  const region = await page.locator('.route-content').boundingBox()
  const slot = await page.locator('.route-content-slot').boundingBox()
  expect(top).not.toBeNull(); expect(region).not.toBeNull(); expect(slot).not.toBeNull()
  expect(region!.y).toBeGreaterThanOrEqual(top!.y + top!.height - 1)
  expect(slot!.height).toBeLessThanOrEqual(region!.height + 1)
  expect(slot!.height).toBeGreaterThan(100)
  const viewport = page.viewportSize()!
  expect(slot!.x + slot!.width).toBeLessThanOrEqual(viewport.width + 1)
  expect(slot!.y + slot!.height).toBeLessThanOrEqual(viewport.height + 1)
  await scroll.evaluate(node => { node.scrollTop = node.scrollHeight })
  await expect.poll(() => scroll.evaluate(node => node.scrollHeight - node.clientHeight - node.scrollTop)).toBeLessThanOrEqual(2)
  const bottom = await scroll.locator('.settings-card').last().boundingBox()
  const scrollBox = await scroll.boundingBox()
  expect(bottom).not.toBeNull()
  expect(bottom!.y + bottom!.height).toBeLessThanOrEqual(scrollBox!.y + scrollBox!.height + 1)
  expect(await page.locator('.top-bar').boundingBox()).toEqual(top)
}

test.describe('Sidebar handoff real layout', () => {
  test.skip(isFullStack(), 'isolated synthetic account and delayed Vite module')
  test.describe.configure({ timeout: 90_000 })
  for (const viewport of [{ width: 1440, height: 600 }, { width: 390, height: 600 }]) {
    test(`settings stays scrollable after rapid navigation and history at ${viewport.width}px`, async ({ page }) => {
      await page.setViewportSize(viewport)
      await installStartupReadinessMocks(page)
      const gate = deferred()
      let requested = false
      await page.route('**/src/views/SettingsView.vue*', async route => {
        requested = true
        await gate.promise
        await route.continue()
      })
      try {
        await page.goto('/', { waitUntil: 'domcontentloaded' })
        await expect(page.locator('.app-shell.is-ready')).toBeVisible({ timeout: 25_000 })
        await expect(page.locator('#messageInput')).toBeVisible()
        const settings = page.locator(viewport.width > 768 ? '.sidebar-menu-bottom' : '.top-bar').getByRole('button', { name: '系统设置', exact: true })
        // No active tutorial: the fixture must not synthesize an empty run and overlay navigation.
        await expect(page.locator('.tutorial-coach-shell')).toHaveCount(0)
        await expect(settings).toHaveCount(1)
        await settings.click(); await settings.click()
        await expect.poll(() => requested).toBe(true)
        await expect(page.locator('.route-content')).toHaveAttribute('aria-busy', 'true')
        await expect(page.locator('#messageInput')).not.toBeVisible()
        await expect(page.getByTestId('route-nav-feedback')).toBeVisible()
      } finally { gate.release() }
      await expect(page).toHaveURL(/\/settings$/)
      await expect(page.locator('.route-content')).not.toHaveAttribute('aria-busy', 'true')
      await checkSettingsScroll(page)
      if (viewport.width > 768) {
        const sidebar = await page.locator('.sidebar-shell').boundingBox()
        const content = await page.locator('.main-content').boundingBox()
        expect(sidebar).not.toBeNull(); expect(content).not.toBeNull()
        expect(sidebar!.width).toBeGreaterThan(0)
        expect(sidebar!.x + sidebar!.width).toBeLessThanOrEqual(content!.x + 1)
      }
      for (let repeat = 0; repeat < 2; repeat++) {
        await page.goBack()
        await expect(page.locator('#messageInput')).toBeVisible()
        await page.goForward()
        await expect(page).toHaveURL(/\/settings$/)
        await expect(page.locator('.route-content-slot .route-view-shell[data-route-scroll-key="/settings"]')).toHaveCount(1)
        await expect.poll(() => page.locator('#view-settings .settings-page__scroll').evaluate(node => node.scrollTop)).toBeGreaterThan(100)
        await checkSettingsScroll(page)
      }
      await test.info().attach(`settings-bottom-${viewport.width}`, { body: await page.screenshot(), contentType: 'image/png' })
    })
  }
  for (const desktop of [false, true]) {
    test(`narrow ${desktop ? 'desktop' : 'web'} shell retains an accessible global search`, async ({ page }) => {
      await page.setViewportSize({ width: desktop ? 800 : 390, height: 640 })
      await installStartupReadinessMocks(page, desktop)
      await page.goto('/', { waitUntil: 'domcontentloaded' })
      await expect(page.locator('.app-shell.is-ready')).toBeVisible({ timeout: 25_000 })
      const trigger = page.getByRole('button', { name: '打开全局搜索', exact: true })
      await expect(trigger).toBeVisible()
      await trigger.click()
      const panel = page.getByRole('dialog', { name: desktop ? '工作空间命令面板' : '全局搜索', exact: true })
      await expect(panel).toBeVisible()
      const input = panel.getByRole('combobox')
      await expect(input).toBeFocused()
      const box = await panel.boundingBox()
      expect(box).not.toBeNull()
      expect(box!.x).toBeGreaterThanOrEqual(0)
      expect(box!.x + box!.width).toBeLessThanOrEqual(page.viewportSize()!.width + 1)
      expect(box!.y + box!.height).toBeLessThanOrEqual(page.viewportSize()!.height + 1)
      await input.press('Escape')
      await expect(panel).toHaveCount(0)
      await expect(trigger).toBeFocused()
      await trigger.click()
      await input.fill('系统设置')
      await input.press('Enter')
      await expect(panel).toHaveCount(0)
      await expect(page.locator('#view-settings')).toBeVisible()
      await checkSettingsScroll(page)
    })
  }
  test('Web navigation leaves no old page overlay and history supersedes a cold load', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 600 })
    await installStartupReadinessMocks(page, false)
    const gate = deferred()
    let requested = false
    await page.route('**/src/views/SettingsView.vue*', async route => {
      requested = true
      await gate.promise
      await route.continue()
    })
    await page.goto('/', { waitUntil: 'domcontentloaded' })
    await expect(page.locator('.app-shell.is-ready')).toBeVisible({ timeout: 25_000 })
    expect(await page.evaluate(() => 'xcagiDesktop' in window)).toBe(false)
    await expect(page.locator('#messageInput')).toBeVisible()
    // Establish a same-document entry using the mounted real router.
    await page.evaluate(async () => {
      const app = document.querySelector('#app') as unknown as {
        __vue_app__: { config: { globalProperties: { $router: { push(path: string): Promise<unknown> } } } }
      }
      await app.__vue_app__.config.globalProperties.$router.push('/?history=ready')
    })
    const loaded = page.waitForResponse(response => response.url().includes('/src/views/SettingsView.vue') && response.status() === 200)
    try {
      await page.getByRole('navigation', { name: '系统', exact: true }).getByRole('button', { name: '系统设置', exact: true }).click()
      await expect.poll(() => requested).toBe(true)
      await expect(page.locator('#messageInput')).not.toBeVisible()
      await page.goBack()
      await expect(page).toHaveURL(/\/$/)
      await expect(page.locator('#messageInput')).toBeVisible()
    } finally { gate.release() }
    await loaded
    // Settle the released module and cancellation past the normal 100ms fade.
    await page.waitForTimeout(200)
    await expect(page).toHaveURL(/\/$/)
    await expect(page.locator('#view-settings')).not.toBeVisible()
    await expect(page.locator('#messageInput')).toBeVisible()
    await expect(page.locator('.route-content')).not.toHaveAttribute('aria-busy', 'true')
    await page.goForward()
    await expect(page).toHaveURL(/history=ready/)
    await expect(page.locator('#messageInput')).toBeVisible()
    await page.getByRole('navigation', { name: '系统', exact: true }).getByRole('button', { name: '系统设置', exact: true }).click()
    await expect(page.locator('#view-settings')).toBeVisible()
    await expect(page.locator('.route-fade-leave-active')).toHaveCount(0)
    await expect(page.locator('.route-content-slot #view-chat')).toHaveCount(0)
    await expect(page.locator('#messageInput')).not.toBeVisible()
    await checkSettingsScroll(page)
    await test.info().attach('web-settings-final', { body: await page.screenshot(), contentType: 'image/png' })
  })

})

test('sidebar footer keeps complete version badges within narrow widths', async ({ page }) => {
  // Isolate the layout from login and release services, using the production CSS.
  const css = [
    '../src/styles/css/base.css',
    '../src/styles/css/components/sidebar.css',
    '../src/components/Sidebar.css',
  ].map(path => readFileSync(new URL(path, import.meta.url), 'utf8')).join('\n')
  await page.setContent(`<style>${css}</style>
    <div class="sidebar" style="height:500px">
      <nav class="sidebar-menu"></nav>
      <div class="sidebar-footer">
        <div class="sidebar-status-mods-row">
          <div class="status-indicator">
            <button class="runtime-health-button"><span class="status-dot"></span>
              <span class="runtime-health-labels"><span>系统正常</span><time>最近检测 12:00</time></span>
            </button>
            <span class="sidebar-update-chip is-info">新版本 v1.0.1.1 已推送</span>
            <span class="sidebar-update-chip is-warn">授权同步待确认</span>
          </div>
          <div class="sidebar-footer-meta"><span class="sidebar-version-chip">v1.0.1.0</span></div>
        </div>
      </div>
    </div>`)
  const sidebar = page.locator('.sidebar')
  const badges = sidebar.locator('.sidebar-update-chip')
  await expect(badges.first()).toHaveText('新版本 v1.0.1.1 已推送')
  for (const width of [156, 180, 236, 280]) {
    await sidebar.evaluate((el, value) => el.style.setProperty('--sidebar-width', value + 'px'), width)
    const result = await badges.evaluateAll(nodes => nodes.map(node => {
      const footer = node.closest('.sidebar-footer')!.getBoundingClientRect()
      const box = node.getBoundingClientRect()
      const range = document.createRange()
      range.selectNodeContents(node)
      const rects = Array.from(range.getClientRects())
      return {
        withinFooter: box.left >= footer.left - 1 && box.right <= footer.right + 1,
        completeText: rects.length > 0 && rects.every(rect =>
          rect.left >= box.left - 1 && rect.right <= box.right + 1 &&
          rect.top >= box.top - 1 && rect.bottom <= box.bottom + 1),
        noHorizontalOverflow: node.scrollWidth <= node.clientWidth + 1,
      }
    }))
    expect(result, `sidebar width ${width}px`).toEqual([
      { withinFooter: true, completeText: true, noHorizontalOverflow: true },
      { withinFooter: true, completeText: true, noHorizontalOverflow: true },
    ])
  }
})
