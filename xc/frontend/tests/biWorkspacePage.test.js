import { afterEach, expect, it, vi } from 'vitest'
import { mount } from '../../mods/system/xcagi-bi/frontend/runtime/index.js'

const totals = {order_count: 26, order_amount: '101.20', paid_amount: '79.00'}
function report(filters, options = {}) {
  return {
    ...filters, kpis: totals, can_drilldown: true, can_export: true,
    trend: [{date: filters.end_date, ...totals}],
    breakdown: [{payment_state: 'partial', ...totals}], ...options,
  }
}
const json = data => ({ok: true, json: async () => data})
let unmount

function open(respond) {
  const root = document.createElement('main')
  const request = vi.fn(async path => {
    const url = new URL(path, 'https://desktop.example')
    return respond(url.pathname, Object.fromEntries(url.searchParams))
  })
  unmount = mount(root, {request, signal: new AbortController().signal})
  return {
    root, request,
    button: label => [...root.querySelectorAll('button')].find(button => button.textContent === label),
    submit() { root.querySelector('form').dispatchEvent(new Event('submit', {cancelable: true})) },
  }
}

afterEach(() => { unmount?.(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('按确认日、币种和收款状态下钻，在翻页时保留条件，按原币展示金额', async () => {
  const orders = []
  const {root, button, submit} = open((path, filters) => {
    if (path === '/report') return json(report(filters))
    expect(path).toBe('/orders')
    orders.push(filters)
    return json({page: Number(filters.page), page_size: 25, total: 26, items: [{
      id: 9, order_no: 'SO-' + filters.page, date: filters.end_date, customer_name: '<img src=x>',
      payment_state: 'partial', order_amount: '101.20', paid_amount: '79.00',
    }]})
  })
  root.querySelector('[name=start_date]').value = '2026-01-01'
  root.querySelector('[name=end_date]').value = '2026-01-15'
  root.querySelector('[name=currency]').value = 'usd'
  submit()
  await vi.waitFor(() => expect(button('部分收款')).toBeDefined())
  expect(root.textContent).toContain('订单额 · USD101.20')
  button('部分收款').click()
  await vi.waitFor(() => expect(root.textContent).toContain('SO-1'))
  expect(root.querySelector('img')).toBeNull()
  expect(root.textContent).toContain('<img src=x>')
  button('下一页').click()
  await vi.waitFor(() => expect(root.textContent).toContain('SO-2'))
  expect(orders[1]).toEqual({start_date: '2026-01-01', end_date: '2026-01-15', currency: 'USD',
    payment_state: 'partial', page: '2', page_size: '25'})
  button('2026-01-15').click()
  await vi.waitFor(() => expect(orders).toHaveLength(3))
  expect(orders[2]).toEqual({start_date: '2026-01-15', end_date: '2026-01-15', currency: 'USD', page: '1', page_size: '25'})
})

it('只读汇总用户看不到明细动作或导出，超长区间不会发起请求', async () => {
  const {root, button, request, submit} = open((_, filters) => json(report(filters, {can_drilldown: false, can_export: false})))
  await vi.waitFor(() => expect(root.textContent).toContain('收款状态分布'))
  expect(button('部分收款')).toBeUndefined()
  expect(button('查看全部订单')).toBeUndefined()
  expect(button('导出汇总 CSV')).toBeUndefined()
  root.querySelector('[name=start_date]').value = '2024-01-01'
  root.querySelector('[name=end_date]').value = '2025-01-01'
  submit()
  expect(root.querySelector('[role=status]').textContent).toContain('366')
  expect(request).toHaveBeenCalledTimes(1)
})

it('后到的旧请求无法覆盖新的空结果，撤权时清除旧经营数据', async () => {
  let finishFirst
  let mode = 'pending'
  const {root, submit} = open((_, filters) => {
    if (mode === 'pending') return new Promise(resolve => { finishFirst = () => resolve(json(report(filters))) })
    if (mode === 'forbidden') return {ok: false, status: 403}
    return json(report(filters, {kpis: {order_count: 0, order_amount: '0.00', paid_amount: '0.00'}, breakdown: [], trend: []}))
  })
  mode = 'empty'
  submit()
  await vi.waitFor(() => expect(root.textContent).toContain('没有符合条件的订单'))
  finishFirst()
  await new Promise(resolve => setTimeout(resolve, 0))
  expect(root.textContent).not.toContain('101.20')
  mode = 'forbidden'
  submit()
  await vi.waitFor(() => expect(root.textContent).toContain('无权'))
  expect(root.textContent).not.toContain('0.00')
})

it('从授权 API 导出当前已展示的汇总，并忽略尚未提交的筛选修改', async () => {
  const csv = new Blob(['币种,订单数\nCNY,26'], {type: 'text/csv'})
  const {root, button, request} = open((path, filters) => path === '/export'
    ? {ok: true, blob: async () => csv} : json(report(filters)))
  let downloaded
  const objectURL = vi.fn(() => 'blob:bi-test')
  class DownloadURL extends URL {}
  DownloadURL.createObjectURL = objectURL
  DownloadURL.revokeObjectURL = vi.fn()
  vi.stubGlobal('URL', DownloadURL)
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () { downloaded = this.download })
  await vi.waitFor(() => expect(button('导出汇总 CSV')).toBeDefined())
  root.querySelector('[name=currency]').value = 'EUR'
  button('导出汇总 CSV').click()
  await vi.waitFor(() => expect(downloaded).toMatch(/-CNY\.csv$/))
  expect(objectURL).toHaveBeenCalledWith(csv)
  expect(request.mock.calls[1][0]).toBe(request.mock.calls[0][0].replace('/report?', '/export?'))
})
