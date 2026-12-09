import { afterEach, expect, it, vi } from 'vitest'
import { mount } from '../../mods/system/xcagi-scm/frontend/runtime/index.js'

const row = {
  product_id: 18, name: '纸箱', product_code: 'BX-18', unit: '个',
  current_quantity: '2.5000', min_stock: '5.0000', suggest_quantity: '7.5000',
  open_quantity: '1.2500', overdue_quantity: '1.2500', net_quantity: '6.2500', unmatched_unit_lines: 0,
}
const response = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body })
let dispose

function page({ product = row, canCreate = true, submit, plan } = {}) {
  const root = document.createElement('div')
  const calls = vi.fn(async (path, init) => {
    if (path.startsWith('/plan?')) return plan ? plan(path) : response({ success: true, data: [product], total: 1, can_create: canCreate })
    if (path.startsWith('/products/18/open-orders?')) return response({
      success: true, total: 1, data: [{ line_id: 12, order_no: 'PO-9', supplier_name: '原料厂', delivery_date: '2026-12-01',
        ordered_quantity: '2.5', received_quantity: '1.25', open_quantity: '1.25', unit: '个', overdue: true }],
    })
    if (path.startsWith('/suppliers?q=')) return response({ data: [{ id: 8, code: 'G8', name: '纸箱厂' }] })
    if (path.startsWith('/warehouses?q=')) return response({ data: [{ id: 3, code: 'W3', name: '中心仓' }] })
    if (path === '/drafts') return submit(JSON.parse(init.body))
    throw Error('unexpected path: ' + path)
  })
  dispose = mount(root, { request: calls, signal: new AbortController().signal })
  const button = label => [...root.querySelectorAll('button')].find(b => b.textContent === label)
  async function click(label) {
    await vi.waitFor(() => expect(button(label)?.disabled).toBe(false))
    button(label).click()
  }
  async function confirm() {
    await click('核对')
    await click('准备采购草稿')
    await vi.waitFor(() => expect(root.querySelectorAll('option')).toHaveLength(4))
    for (const select of root.querySelectorAll('select')) {
      select.selectedIndex = 1
      select.dispatchEvent(new Event('change'))
    }
    const price = root.querySelector('input[inputmode=decimal]')
    price.value = '0.1234'
    price.dispatchEvent(new Event('input'))
    await vi.waitFor(() => expect(button('确认提交采购草稿').disabled).toBe(false))
    button('确认提交采购草稿').form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }))
  }
  return { root, calls, button, click, confirm }
}
afterEach(() => { dispose?.() })

it('shows authoritative PO evidence and the ERP draft number after explicit confirmation', async () => {
  const submit = vi.fn(async () => response({ success: true, data: { id: 42, order_no: 'AGPO-42', status: 'draft' } }))
  const { root, confirm, calls } = page({ submit })
  await confirm()
  await vi.waitFor(() => expect(root.textContent).toContain('AGPO-42'))
  expect(submit).toHaveBeenCalledExactlyOnceWith({
    product_id: 18, supplier_id: 8, warehouse_id: 3, quantity: '6.2500', unit_price: '0.1234',
    request_id: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i),
  })
  expect(calls.mock.calls.filter(([path]) => path.startsWith('/plan?'))).toHaveLength(2)
})

it('keeps the original payload after a transport failure and reports the pending approval receipt', async () => {
  const submit = vi.fn().mockRejectedValueOnce(Error('connection lost')).mockResolvedValueOnce(response({
    success: false, pending_approval: true, run_id: 'run-7', approval_request_id: 'approval-5',
  }, 202))
  const { root, click, confirm } = page({ submit })
  await confirm()
  await click('用原请求重试')
  await vi.waitFor(() => expect(root.textContent).toContain('审批编号 approval-5'))
  expect(submit.mock.calls[0][0]).toEqual(submit.mock.calls[1][0])
  expect(root.textContent).toContain('run-7')
  expect(root.textContent).not.toContain('ERP 采购草稿已创建')
})

it('displays a recovered draft as the original receipt after a lost response', async () => {
  const submit = vi.fn().mockRejectedValueOnce(Error('response lost')).mockResolvedValueOnce(response({
    success: true, deduplicated: true, run_id: 'original-run', data: { id: 42, order_no: 'AGPO-42', status: 'draft' },
  }))
  const { root, click, confirm } = page({ submit })
  await confirm()
  await click('用原请求重试')
  await vi.waitFor(() => expect(root.textContent).toContain('已找回原采购申请的创建回执'))
  expect(root.textContent).toContain('AGPO-42')
  expect(root.textContent).toContain('original-run')
  expect(submit.mock.calls[0][0]).toEqual(submit.mock.calls[1][0])
})

it('keeps an inconclusive lookup after a lost response in reconciliation', async () => {
  const submit = vi.fn().mockRejectedValueOnce(Error('response lost')).mockResolvedValueOnce(response({}, 409))
  const { root, click, confirm } = page({ submit })
  await confirm()
  await click('用原请求重试')
  await vi.waitFor(() => expect(root.textContent).toContain('未能确认原采购回执'))
  expect(submit.mock.calls[0][0]).toEqual(submit.mock.calls[1][0])
})

it('honors reconciliation and forbids automatic repeat submission', async () => {
  const { root, button, confirm } = page({ submit: () => response({
    success: false, reconciliation_required: true, retryable: false, run_id: 'run-4',
  }, 202) })
  await confirm()
  await vi.waitFor(() => expect(root.textContent).toContain('执行编号 run-4'))
  expect(button('用原请求重试')).toBeUndefined()
  expect(root.textContent).not.toContain('ERP 采购草稿已创建')
})

it.each([[false, row], [true, { ...row, net_quantity: null, unmatched_unit_lines: 1 }], [true, { ...row, net_quantity: '0.0000' }]])(
  'permits viewing and tracing only when purchase would be unauthorized, uncertain or unnecessary',
  async (canCreate, product) => {
    const { root, button, click, calls } = page({ canCreate, product })
    await click('核对')
    await vi.waitFor(() => expect(root.textContent).toContain('PO-9'))
    expect(root.textContent).toContain('原料厂')
    expect(root.textContent).toContain('已逾期')
    expect(button('准备采购草稿')).toBeUndefined()
    expect(calls.mock.calls.every(([path]) => !path.startsWith('/suppliers'))).toBe(true)
  },
)

it('distinguishes denied data from an empty plan and can refresh after the failure', async () => {
  const plan = vi.fn().mockResolvedValueOnce(response({ detail: 'sensitive' }, 403))
    .mockResolvedValueOnce(response({ success: true, data: [], total: 0, can_create: false }))
  const { root, click } = page({ plan })
  await vi.waitFor(() => expect(root.textContent).toContain('无权读取'))
  expect(root.textContent).not.toContain('sensitive')
  expect(root.textContent).not.toContain('当前没有')
  await click('刷新计划')
  await vi.waitFor(() => expect(root.textContent).toContain('当前没有低于安全库存的启用商品'))
})
