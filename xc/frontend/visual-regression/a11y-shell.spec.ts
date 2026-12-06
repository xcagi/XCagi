import { test, expect } from '@playwright/test'
import { installStartupReadinessMocks } from '../e2e/startup-readiness-fixture'
import { capture, isolate } from './capture'

test.use({ deviceScaleFactor: 2 })

for (const colorScheme of ['light', 'dark'] as const) {
  for (const [width, height] of [[1024, 768], [768, 1024]]) {
    test('desktop a11y keyboard ' + colorScheme + '-' + width, async ({ page, baseURL }) => {
      await page.setViewportSize({ width, height })
      await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' })
      await isolate(page, baseURL!)
      await installStartupReadinessMocks(page)
      await page.goto('/', { waitUntil: 'domcontentloaded' })
      await expect(page.locator('.app-shell.is-ready')).toBeVisible({ timeout: 30000 })
      const composer = page.locator('#messageInput')
      await expect(composer).toBeVisible()
      await composer.fill('请核对订单差异')
      await composer.focus()
      await expect(composer).toBeFocused()
      const viewport = page.locator('.chat-rich-text').filter({ has: composer })
      await composer.blur()
      const idleShadow = await viewport.evaluate(element => getComputedStyle(element).boxShadow)
      await composer.focus()
      await expect(composer).toHaveCSS('outline-style', 'none')
      await expect(viewport).toHaveCSS('outline-style', 'none')
      const focusShadow = await viewport.evaluate(element => getComputedStyle(element).boxShadow)
      expect(focusShadow).not.toBe(idleShadow)
      expect(focusShadow).toContain('inset')
      expect(focusShadow).toContain(await viewport.evaluate(element => getComputedStyle(element).color))
      await capture(page, 'a11y-composer-focused-' + colorScheme + '-' + width, 'device')
      await page.keyboard.press('Tab')
      await expect(composer).not.toBeFocused()
      expect(await page.evaluate(() => !!document.activeElement && document.activeElement !== document.body)).toBe(true)
      expect(await page.evaluate(() => document.activeElement?.matches(':focus-visible'))).toBe(true)
      const tabIndicator = await page.evaluate(() => {
        const element = document.activeElement as HTMLElement
        const style = getComputedStyle(element)
        return { label: element.getAttribute('aria-label') || element.title || element.tagName,
          outlineStyle: style.outlineStyle, outlineWidth: Number.parseFloat(style.outlineWidth), boxShadow: style.boxShadow }
      })
      expect(tabIndicator.outlineStyle, 'Tab focus outline: ' + tabIndicator.label).toBe('solid')
      expect(tabIndicator.outlineWidth, 'Tab focus width: ' + tabIndicator.label).toBeGreaterThan(0)
      expect(tabIndicator.boxShadow, 'Tab focus outer ring: ' + tabIndicator.label).not.toBe('none')
      await capture(page, 'a11y-composer-tab-' + colorScheme + '-' + width, 'device')
    })
  }
}

test('multiline keyboard focus stays on the scroll viewport in forced colors', async ({ page, baseURL }) => {
  await isolate(page, baseURL!)
  await installStartupReadinessMocks(page)
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await expect(page.locator('.app-shell.is-ready')).toBeVisible({ timeout: 30000 })
  const composer = page.locator('#messageInput')
  const viewport = page.locator('.chat-rich-text').filter({ has: composer })
  await composer.fill(Array.from({ length: 50 }, (_, i) => 'draft line ' + i).join('\n'))
  await composer.focus()
  await expect.poll(() => viewport.evaluate(el => el.scrollHeight - el.clientHeight)).toBeGreaterThan(0)
  await viewport.evaluate(el => { el.scrollTop = 0 })
  expect(await viewport.evaluate(el => el.scrollTop)).toBe(0)
  await expect(viewport).toHaveCSS('box-shadow', /inset/)
  await page.emulateMedia({ forcedColors: 'active' })
  await expect(viewport).toHaveCSS('outline-style', 'solid')
  await expect(viewport).toHaveCSS('outline-width', '2px')
  await composer.blur()
  await expect(viewport).not.toHaveCSS('outline-style', 'solid')
})
