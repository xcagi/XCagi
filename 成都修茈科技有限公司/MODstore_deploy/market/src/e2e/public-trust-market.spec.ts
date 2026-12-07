import { expect, test } from '@playwright/test'

test.use({ channel: 'chrome' })

test('a guest can browse, filter and open a public product before signing in to buy', async ({ page }) => {
  test.setTimeout(120_000)

  const invoice = { id: 42, pkg_id: 'invoice-fixture-employee', name: '验收用对账员工' }
  const inventory = { id: 43, pkg_id: 'inventory-fixture-employee', name: '验收用库存员工' }
  const product = { artifact: 'employee_pack', material_category: 'ai_employee', version: '1.0.0', price: 12, purchased: false }
  const writes: string[] = []
  const authorizedReads: string[] = []

  await page.route(url => url.pathname.startsWith('/api/'), async (route) => {
    const request = route.request()
    const { pathname, searchParams } = new URL(request.url())
    if (pathname === '/api/payment/checkout' || pathname.endsWith('/buy')) {
      writes.push(pathname)
      return route.fulfill({ status: 401, json: { detail: '登录后购买' } })
    }
    if (request.headers().authorization) authorizedReads.push(pathname)
    if (pathname === '/api/market/catalog') {
      const collection = searchParams.get('collection')
      const rows = collection ? [] : [invoice, inventory]
      const query = searchParams.get('q') || ''
      const items = rows.filter(row => row.name.includes(query)).map(row => ({ ...product, ...row }))
      return route.fulfill({ json: { items, total: items.length } })
    }
    if (pathname === '/api/market/facets') return route.fulfill({ json: { artifacts: ['employee_pack'] } })
    if (pathname === '/api/market/catalog/42') return route.fulfill({ json: { ...product, ...invoice } })
    if (pathname === '/api/market/catalog/42/reviews') return route.fulfill({ json: { reviews: [], total: 0, average_rating: 0 } })
    return route.fulfill({ status: 404, json: { detail: 'No fixture for this endpoint' } })
  })

  // Use the project base URL so deployed /market/ and a root-mounted development build are both covered.
  await page.goto('./')
  await expect(page.getByRole('heading', { name: 'AI 市场', exact: true })).toBeVisible({ timeout: 60_000 })
  await expect(page).toHaveURL(url => url.pathname.endsWith('/ai-store'))
  const categories = page.getByRole('navigation', { name: '员工分类', exact: true })
  await expect(page.getByRole('heading', { name: invoice.name })).toBeVisible()
  await expect(page.getByRole('link', { name: '详情', exact: true })).toHaveCount(2)

  await categories.getByRole('button', { name: '宿主基础员工' }).click()
  await expect(page).toHaveURL(url => url.searchParams.get('nav') === 'host_foundation')
  await page.reload()
  await expect(page.getByText('暂无符合条件的员工，请调整搜索条件或切换分类。')).toBeVisible()
  await expect(page.getByRole('link', { name: '详情', exact: true })).toHaveCount(0)
  await categories.getByRole('button', { name: '全部员工' }).click()
  await expect(page.getByRole('heading', { name: inventory.name })).toBeVisible()
  await expect(page.getByRole('heading', { name: invoice.name })).toBeVisible()
  await page.getByRole('searchbox').fill('对账')
  await page.getByRole('button', { name: '搜索', exact: true }).click()
  await expect(page.getByRole('heading', { name: inventory.name })).toHaveCount(0)
  const card = page.getByRole('article').filter({ has: page.getByRole('heading', { name: invoice.name }) })
  await card.getByRole('link', { name: '详情' }).click()
  await expect(page).toHaveURL(url => url.pathname.endsWith('/catalog/42'))
  await expect(page.getByRole('heading', { level: 1, name: invoice.name })).toBeVisible()

  await page.getByRole('button', { name: '购买', exact: true }).click()
  await expect(page).toHaveURL(url => url.pathname.endsWith('/login') && url.searchParams.get('redirect') === '/catalog/42')
  expect(writes).toEqual([])
  expect(authorizedReads).toEqual([])
})
