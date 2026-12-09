import {afterEach, describe, expect, it, vi} from 'vitest'
import {mount} from '../../mods/system/xcagi-fms/frontend/runtime/index.js'

const dashboard = {
  total_revenue: 100, total_cost: 40, gross_profit: 60, gross_margin_pct: 60, total_payable: 20,
  manual_by_currency: {USD: {receipt: 10.75, payment: 0}, CNY: {receipt: 80, payment: 20}},
}
function response(body, status = 200) {
  return {ok: status < 400, status, json: async () => body}
}
const ledger = {success: true, data: [], total: 0, page: 1, per_page: 20}
let cleanup
afterEach(() => cleanup?.())

function open({create = true, overview = dashboard, handle} = {}) {
  const root = document.createElement('main')
  const request = vi.fn(async (path, init) => {
    if (path === '/dashboard') return response({success: true, data: overview, permissions: {create}})
    return handle(path, init)
  })
  cleanup = mount(root, {request, signal: new AbortController().signal})
  const button = label => [...root.querySelectorAll('button')].find(node => node.textContent === label)
  return {root, request, button}
}
async function fillVoucher(ui) {
  await vi.waitFor(() => expect(ui.button('登记凭证').hidden).toBe(false))
  ui.button('登记凭证').click()
  const form = ui.root.querySelector('fieldset').form
  form.querySelector('select').value = 'receipt'
  form.querySelector('input[type="number"]').value = '45.20'
  form.querySelector('input[pattern]').value = 'USD'
  return () => form.dispatchEvent(new Event('submit', {cancelable: true}))
}

describe('已安装的 FMS 工作台', () => {
  it('按币种显示收付款；只读用户能查看采购应付并翻页', async () => {
    const ui = open({create: false, handle: path => response({...ledger, total: 21, data: [
      {order_no: path.includes('page=2&') ? 'PO-21' : 'PO-1', supplier_name: '五金厂', outstanding: 15.25},
    ]})})
    await vi.waitFor(() => expect(ui.root.textContent).toContain('USD10.750.00'))
    expect(ui.root.textContent).toContain('CNY80.0020.00')
    expect(ui.button('登记凭证').hidden).toBe(true)
    ui.button('采购应付').click()
    await vi.waitFor(() => expect(ui.root.textContent).toContain('PO-1五金厂'))
    ui.button('下一页').click()
    await vi.waitFor(() => expect(ui.root.textContent).toContain('PO-21五金厂'))
    expect(ui.request.mock.lastCall[0]).toBe('/payables?page=2&per_page=20')
    expect(ui.button('下一页').disabled).toBe(true)
  })

  it('采购单缺金额时保留已知指标，将未结应付标记为待核对', async () => {
    const ui = open({overview: {...dashboard, total_payable: null}})
    await vi.waitFor(() => expect(ui.root.textContent).toContain('有未结采购单缺少单据金额'))
    expect(ui.root.querySelector('tbody tr td:last-child').textContent).toBe('—')
    expect(ui.root.textContent).toContain('USD10.750.00')
  })

  it('看板和应收列表共享业务日期区间，清除筛选后仍保留当前视图', async () => {
    const ui = open({handle: path => path.startsWith('/dashboard')
      ? response({success: true, data: dashboard, permissions: {create: true}}) : response(ledger)})
    await vi.waitFor(() => expect(ui.root.textContent).toContain('当前未结采购应付（全期）'))
    const [from, to] = ui.root.querySelectorAll('.fms-period input')
    from.value = '2026-12-01'
    to.value = '2026-12-07'
    ui.root.querySelector('.fms-period').dispatchEvent(new Event('submit', {cancelable: true}))
    expect(ui.request.mock.lastCall[0]).toBe('/dashboard?start_date=2026-12-01&end_date=2026-12-07')
    ui.button('应收与收款').click()
    expect(ui.request.mock.lastCall[0]).toBe('/receivables?page=1&per_page=20&start_date=2026-12-01&end_date=2026-12-07')
    ui.button('清除日期').click()
    expect(ui.request.mock.lastCall[0]).toBe('/receivables?page=1&per_page=20')
  })

  it('拒绝重复点击，验证失败允许使用原标识修改，同步展示确认后的流水', async () => {
    let validated = false
    const ui = open({handle: (path, init) => {
      if (init?.method === 'POST') {
        if (validated) return response({success: true, data: {id: 7}})
        validated = true
        return response({detail: []}, 422)
      }
      return response({...ledger, total: 1, data: [{id: 7, amount: 45.20, currency: 'USD', transaction_type: 'receipt'}]})
    }})
    const submit = await fillVoucher(ui)
    submit()
    submit()
    await vi.waitFor(() => expect(ui.root.textContent).toContain('检查凭证字段'))
    submit()
    await vi.waitFor(() => expect(ui.root.querySelector('tbody').textContent).toContain('USD45.20'))
    expect(ui.root.textContent).toContain('凭证编号 7')
    const posts = ui.request.mock.calls.filter(([, init]) => init?.method === 'POST')
    expect(posts.length).toBe(2)
    const data = JSON.parse(posts[0][1].body)
    expect(data).toMatchObject({amount: '45.20', currency: 'USD', transaction_type: 'receipt'})
    expect(data.request_id).toMatch(/^[0-9a-f-]{36}$/i)
    expect(JSON.parse(posts[1][1].body).request_id).toBe(data.request_id)
    expect(ui.request.mock.lastCall[0]).toBe('/transactions?page=1&per_page=20')
  })

  it.each([
    [{success: true, pending_approval: true, approval_request_id: 'a'}, '等待审批'],
    [{success: false, reconciliation_required: true}, '结果待核对'],
    [{success: true, execution_state: 'queued'}, '等待执行结果'],
  ])('保留非终态回执和任务标识，不自动重投', async (receipt, expected) => {
    const ui = open({handle: () => response({...receipt, task_id: 'T18'}, 202)})
    const submit = await fillVoucher(ui)
    submit()
    await vi.waitFor(() => expect(ui.root.textContent).toContain(expected))
    expect(ui.root.textContent).toContain('T18')
    expect(ui.root.textContent).not.toContain('已登记凭证')
    expect(ui.request).toHaveBeenCalledTimes(2)
  })

  it('请求出错后保留请求标识，不把断线当作登记成功', async () => {
    const ui = open({handle: () => { throw new TypeError('unavailable') }})
    const submit = await fillVoucher(ui)
    submit()
    await vi.waitFor(() => expect(ui.root.textContent).toContain('连接中断'))
    expect(ui.root.textContent).toContain(JSON.parse(ui.request.mock.lastCall[1].body).request_id)
    expect(ui.root.textContent).not.toContain('已登记凭证')
    expect(ui.request).toHaveBeenCalledTimes(2)
  })
})
