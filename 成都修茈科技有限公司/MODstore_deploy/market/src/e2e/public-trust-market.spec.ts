import { expect, test } from '@playwright/test'

test.use({ channel: 'chrome' })

const base = { version: '1.0.0', artifact: 'employee_pack', compliance_status: 'approved', description: '公开验收用员工' }
const invoice = { ...base, id: 42, pkg_id: 'xc-smart-accountant', name: '验收用对账员工', industry: '制造业', price: 12, security_level: 'enterprise' }
const inventory = { ...base, id: 43, pkg_id: 'inventory-fixture-employee', name: '验收用库存员工', industry: '通用', price: 0, security_level: 'personal' }
const detail = { ...invoice, capabilities: [{ label: '对账核对' }], author: { username: '验收员工库' }, install_count: 3, favorite_count: 2 }

test('a guest can browse, filter, search and open a public employee from the live catalog', async ({ page }) => {
  test.setTimeout(120_000)
  const requests: Array<{ pathname: string; method: string; authorized: boolean }> = []
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const request = route.request()
    const { pathname } = new URL(request.url())
    requests.push({ pathname, method: request.method(), authorized: Boolean(request.headers().authorization) })
    if (pathname === '/api/market/catalog') return route.fulfill({ json: { items: [invoice, inventory], total: 2 } })
    if (pathname === `/api/market/catalog/${invoice.id}`) return route.fulfill({ json: detail })
    return route.fulfill({ status: 404, json: { detail: 'No fixture for this endpoint' } })
  })

  // Use the project base URL so deployed /market/ and a root-mounted development build are both covered.
  await page.goto('./')
  await expect(page.getByRole('heading', { name: /聘用一位 AI 同事/ })).toBeVisible({ timeout: 60_000 })
  await expect(page).toHaveURL(url => url.pathname.endsWith('/market/'))
  await expect(page.locator('#employeeGrid .emp-card')).toHaveCount(2)
  await expect(page.getByRole('heading', { name: invoice.name, exact: true })).toBeVisible()
  await expect(page.locator('#statListings')).toHaveText('2')

  await page.locator('#categoryFilters [data-category="finance"]').click()
  await expect(page.locator('#employeeGrid .emp-card')).toHaveCount(1)
  await expect(page.getByRole('heading', { name: inventory.name, exact: true })).toHaveCount(0)

  await page.locator('#clearFilters').click()
  await page.locator('#heroQuery').fill('对账')
  await expect(page.locator('#employeeGrid .emp-card')).toHaveCount(1)

  await page.locator(`#employeeGrid .emp-card[data-id="${invoice.id}"] [data-action="details"]`).click()
  const drawer = page.getByRole('dialog', { name: invoice.name })
  await expect(drawer.locator('#detailExtras')).toContainText('对账核对')
  await expect(drawer.locator('#detailExtras')).toContainText('验收员工库')
  await drawer.locator('[data-save]').click()
  await expect(drawer.locator('[data-save]')).toHaveText('已收藏')
  await expect.poll(() => page.evaluate(() => window.localStorage.getItem('xcagi-zh-shortlist-v2'))).toContain(String(invoice.id))
  await drawer.getByRole('button', { name: '关闭条目' }).click()
  await expect(drawer).toBeHidden()

  expect(requests.every(entry => entry.method === 'GET' && !entry.authorized)).toBe(true)
  expect(requests.map(entry => entry.pathname)).toEqual(expect.arrayContaining(['/api/market/catalog', `/api/market/catalog/${invoice.id}`]))
})
