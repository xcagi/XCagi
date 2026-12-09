import { expect, it, vi } from 'vitest'
import { mount } from '../../mods/system/xcagi-mes/frontend/runtime/index.js'

const allPermissions = ['query_orders', 'query_boms', 'preview_material_requirements', 'create_order', 'confirm_order', 'consume', 'report', 'finish']
const receipt = data => ({ ok: true, json: async () => ({ success: true, ...data }) })
const list = data => ({ data, total: data.length, page: 1, per_page: 30 })
const warehouse = { id: 9, name: '主仓' }
const draft = {
  id: 5, order_no: 'MO-5', quantity: 10, warehouse_id: 9,
  product_id: 23, product_name: '控制器', status: 'draft',
  lines: [{ product_name: '面板', unit: '件', quantity: 10, consumed_quantity: 0 }],
}

function setup(request) {
  const root = document.createElement('main')
  const unmount = mount(root, { request, signal: new AbortController().signal })
  const button = label => [...root.querySelectorAll('button')].find(item => item.textContent === label)
  const ready = () => vi.waitFor(() => expect(root.querySelector('fieldset').disabled).toBe(false))
  return { root, unmount, button, ready }
}

it('previews the selected BOM and reuses the visible order number if creation loses its receipt', async () => {
  let created = false
  const numbers = []
  const request = vi.fn(async (path, init) => {
    if (path.startsWith('/orders/5/reports?')) return receipt(list([]))
    if (path.startsWith('/orders?')) return receipt({ ...list(created ? [draft] : []), permissions: allPermissions })
    if (path === '/warehouses') return receipt({ data: [warehouse] })
    if (path.startsWith('/boms?')) return receipt(list([{ id: 2, code: 'B-2', product_name: '控制器' }]))
    if (path === '/preview') {
      expect(JSON.parse(init.body)).toEqual({ bom_id: 2, quantity: 10, warehouse_id: 9 })
      return receipt({ data: { all_materials_sufficient: false, materials: [
        { product_name: '面板', required_quantity: 10, available_quantity: 6, shortage_quantity: 4, unit: '件' },
      ] } })
    }
    if (path === '/orders') {
      const { order_no, ...args } = JSON.parse(init.body)
      expect(args).toEqual({ bom_id: 2, quantity: 10, warehouse_id: 9 })
      numbers.push(order_no)
      if (numbers.length === 1) throw new TypeError('连接中断')
      created = true
      return receipt({ data: draft })
    }
    if (path === '/orders/5') return receipt({ data: { ...draft, movements: [] } })
    throw Error(path)
  })
  const ui = setup(request)
  await ui.ready()
  ui.button('新建工单').click()
  await ui.ready()
  const form = ui.root.querySelector('form')
  const [bom, location] = form.querySelectorAll('select')
  ui.button('预估用料').click()
  expect(request.mock.calls.some(([path]) => path === '/preview')).toBe(false)
  bom.value = '2'
  location.value = '9'
  form.querySelector('input[type=number]').value = '10'
  ui.button('预估用料').click()
  await ui.ready()
  expect(ui.root.textContent).toContain('当前存在缺料')
  form.requestSubmit()
  await ui.ready()
  expect(ui.root.textContent).toContain('连接中断')
  form.requestSubmit()
  await ui.ready()
  expect(numbers).toHaveLength(2)
  expect(numbers[0]).toMatch(/^MO-/)
  expect(numbers[1]).toBe(numbers[0])
  expect(ui.button('下达工单')).toBeDefined()
  ui.unmount()
})

it('uses the server state for each transition and reads inventory movements after completion', async () => {
  let state = 'draft'
  const request = vi.fn(async (path, init) => {
    const order = { ...draft, status: state }
    if (path.startsWith('/orders/5/reports?')) return receipt(list([]))
    if (path.startsWith('/orders?')) return receipt({ ...list([order]), permissions: allPermissions })
    if (path === '/warehouses') return receipt({ data: [warehouse] })
    if (path === '/orders/5') return receipt({ data: { ...order,
      movements: state === 'done' ? [{ transaction_type: 'in', transaction_id: 808, quantity: 10, warehouse_id: 9, batch_no: '批次T3' }] : [] } })
    expect(init.method).toBe('POST')
    if (state === 'draft') {
      expect(path).toBe('/orders/5/confirm')
      state = 'confirmed'
    } else {
      expect(JSON.parse(init.body)).toEqual({ warehouse_id: 9 })
      expect(path).toBe(state === 'confirmed' ? '/orders/5/consume' : '/orders/5/finish')
      state = state === 'confirmed' ? 'in_progress' : 'done'
    }
    return receipt({ data: { ...order, status: state } })
  })
  const ui = setup(request)
  await ui.ready()
  for (const action of ['MO-5', '下达工单', '确认领料出库', '确认完工入库']) {
    ui.button(action).click()
    await ui.ready()
  }
  expect(ui.root.textContent).toContain('已完工')
  expect(ui.root.textContent).toContain('批次T3')
  expect(ui.button('确认完工入库')).toBeUndefined()
  ui.unmount()
})

it('read-only actors can open order evidence without a write control or warehouse query', async () => {
  const request = vi.fn(async path => {
    if (path.startsWith('/orders/5/reports?')) return receipt(list([]))
    if (path.startsWith('/orders?')) return receipt({ ...list([draft]), permissions: ['query_orders'] })
    expect(path).toBe('/orders/5')
    return receipt({ data: { ...draft, movements: [] } })
  })
  const ui = setup(request)
  await ui.ready()
  ui.button('MO-5').click()
  await ui.ready()
  expect(ui.button('新建工单')).toBeUndefined()
  expect(ui.button('下达工单')).toBeUndefined()
  expect(ui.root.textContent).toContain('暂无库存流水')
  ui.unmount()
  expect(ui.root.childElementCount).toBe(0)
})

it('keeps the operation report identity across an uncertain response, and refreshes its persisted receipt', async () => {
  const inProgress = { ...draft, status: 'in_progress' }
  const keys = []
  let persisted = []
  const request = vi.fn(async (path, init) => {
    if (path === '/orders/5') return receipt({ data: { ...inProgress, movements: [] } })
    if (path === '/warehouses') return receipt({ data: [warehouse] })
    if (path.startsWith('/orders?')) return receipt({ ...list([inProgress]), permissions: allPermissions })
    if (path.startsWith('/orders/5/reports?')) return receipt(list(persisted))
    expect(path).toBe('/orders/5/reports')
    const { request_id, ...values } = JSON.parse(init.body)
    keys.push(request_id)
    expect(values).toEqual({ operation: '车削', work_center: '车床A', shift: '早班', good_quantity: 6 })
    persisted = [{ ...values, operator: '张工', reported_at: '2026-12-09T06:30:00' }]
    if (keys.length === 1) throw Error('响应中断')
    return receipt({ data: persisted[0] })
  })
  const ui = setup(request)
  await ui.ready()
  ui.button('MO-5').click()
  await ui.ready()
  const form = ui.root.querySelector('form')
  const fields = form.querySelectorAll('input')
  for (const [i, value] of ['车削', '车床A', '早班', '6'].entries()) fields[i].value = value
  form.requestSubmit()
  await ui.ready()
  expect(ui.root.textContent).toContain('响应中断')
  form.requestSubmit()
  await ui.ready()
  expect(keys[0]).toMatch(/^RPT-/)
  expect(keys).toEqual([keys[0], keys[0]])
  expect(ui.root.textContent).toContain('张工')
  expect(ui.root.querySelector('form')).not.toBe(form)
  ui.unmount()
})
