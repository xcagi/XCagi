import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '../../../mods/system/xcagi-wms/frontend/runtime/index.js'

const source = { id: 7, kind: 'pick', product_id: 2, product_name: '纸箱', warehouse_id: 3,
  warehouse_name: '东库', location_name: 'A-02', batch_no: 'B1', quantity: '10.25', unit: '件' }
const assigned = { id: 8, movement_id: 7, source, kind: 'pick', status: 'assigned', wave: 'W-A',
  assignee: '林一', expected_quantity: '10.25', completed_quantity: null, shortage_quantity: null,
  can_cancel: true, version: 1, history: [{ version: 1, action: 'dispatch', at: '2026-12-01T01:00:00Z',
    actor_name: '主管', params: { wave: 'W-A', assignee: '林一' } }] }
const envelope = (data, extra = {}) => ({ data, page: 1, per_page: 20, total: data.length, ...extra })
const json = (value, status = 200) => ({ status, ok: status < 400, json: async () => value })
let root, stop, controller

function start(handler) {
  root = document.createElement('main')
  document.body.append(root)
  controller = new AbortController()
  const request = vi.fn(handler)
  stop = mount(root, { request, signal: controller.signal })
  return request
}

function click(label) {
  const element = [...root.querySelectorAll('button')].find(item => item.textContent === label)
  expect(element, label).toBeTruthy()
  element.click()
}
function field(label) {
  const item = [...root.querySelectorAll('label')].find(node => node.firstChild.textContent.trim() === label)
  expect(item, label).toBeTruthy()
  return item.querySelector('input,select')
}
function enter(label, value) {
  const item = field(label)
  item.value = value
  item.dispatchEvent(new Event(item.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }))
}
async function shows(text) {
  await vi.waitFor(() => expect(root.textContent).toContain(text))
}
afterEach(() => { stop?.(); root?.remove() })

describe('signed WMS runtime workspace', () => {
  it('dispatches from a posted ERP movement, reports a shortage, and closes with a handover reference', async () => {
    const writes = []
    let task
    start(async (path, options = {}) => {
      if (path.startsWith('/sources?')) return json(envelope([source]))
      if (path.startsWith('/tasks?')) return json(envelope(task ? [task] : [], { can_edit: true }))
      const body = JSON.parse(options.body)
      writes.push({ path, ...body })
      if (path === '/tasks') task = { ...assigned }
      else {
        const status = body.action === 'report' ? 'exception' : 'closed'
        task = { ...task, status, can_cancel: false, version: task.version + 1, completed_quantity: '9.25', shortage_quantity: '1',
          history: [...task.history, { action: body.action, actor_name: '库管', at: '2026-12-01T02:00:00Z', params: body }] }
      }
      return json(task)
    })
    await shows('当前筛选下没有仓储作业')
    click('从 ERP 流水派工')
    await shows('选择流水 #7')
    click('选择流水 #7')
    await shows('B1')
    enter('派工波次', 'W-A')
    enter('执行人', '林一')
    click('确认派工')
    await shows('作业 #8 · 待报工')
    expect(writes[0]).toEqual({ path: '/tasks', request_id: expect.stringMatching(/^[\da-f-]{36}$/), source_id: 7, wave: 'W-A', assignee: '林一' })
    enter('实作数量', '9.25')
    click('提交作业记录')
    expect(writes).toHaveLength(1)
    enter('短少原因', '现场少一件')
    click('提交作业记录')
    await shows('作业 #8 · 待处理差异')
    enter('办理操作', 'accept_shortage')
    enter('处理原因', '复核确认短少')
    enter('交接凭证号', 'J-217')
    click('提交作业记录')
    await shows('作业 #8 · 已结单')
    expect(root.textContent).toContain('凭证 J-217')
    expect(writes.slice(1)).toEqual([
      { path: '/tasks/8/actions', action: 'report', expected_version: 1, completed_quantity: '9.25', reason: '现场少一件' },
      { path: '/tasks/8/actions', action: 'accept_shortage', expected_version: 2, reason: '复核确认短少', handover_ref: 'J-217' },
    ])
    expect(root.querySelector('form')).toBeNull()
  })

  it('retains the creation request ID after a lost acknowledgement and links existing work from ERP sources', async () => {
    const attempts = []
    start(async (path, options = {}) => {
      if (path.startsWith('/sources?')) return json(envelope([{ ...source, id: 6, task_id: 4 }, source]))
      if (path.startsWith('/tasks?')) return json(envelope([], { can_edit: true }))
      if (path === '/tasks/4') return json({ ...assigned, id: 4 })
      attempts.push(JSON.parse(options.body).request_id)
      if (attempts.length === 1) throw new TypeError('连接中断')
      return json(assigned)
    })
    await shows('当前筛选下没有仓储作业')
    click('从 ERP 流水派工')
    await shows('流水 #6 · 打开作业 #4')
    click('流水 #6 · 打开作业 #4')
    await shows('作业 #4 · 待报工')
    click('从 ERP 流水派工')
    await shows('选择流水 #7')
    click('选择流水 #7')
    enter('派工波次', 'W-A')
    enter('执行人', '林一')
    click('确认派工')
    await shows('连接中断')
    click('确认派工')
    await shows('作业 #8 · 待报工')
    expect(attempts).toHaveLength(2)
    expect(attempts[0]).toEqual(attempts[1])
  })

  it('paginates and filters, permits only reading for view access, and clears business data after access revocation', async () => {
    let permitted = true
    const request = start(async path => {
      if (!permitted) return json({ detail: '拒绝访问' }, 403)
      if (path === '/tasks/8') return json(assigned)
      const params = new URL('https://example.test' + path).searchParams
      return json(envelope([assigned], { can_edit: false, total: 21, page: Number(params.get('page')) }))
    })
    await shows('林一')
    expect([...root.querySelectorAll('button')].find(item => item.textContent === '从 ERP 流水派工').hidden).toBe(true)
    click('下一页')
    await shows('第 2 页')
    enter('波次', 'W-A')
    enter('作业状态', 'assigned')
    await shows('第 1 页')
    expect(request.mock.calls.at(-1)[0]).toContain('page=1&per_page=20&status=assigned&wave=W-A')
    click('作业 #8')
    await shows('作业 #8 · 待报工')
    expect(root.querySelector('form')).toBeNull()
    permitted = false
    click('刷新详情')
    await shows('当前账号无法访问')
    expect(root.textContent).not.toContain('林一')
    expect(root.textContent).not.toContain('W-A')
  })

  it('filters bins and binds each confirmation to the unchanged stock row, exact count and ERP preview', async () => {
    const writes = []
    const stock = { ...source, id: 13, location_code: 'A-02', reserved_quantity: '1.00', available_quantity: '9.25' }
    const request = start(async (path, options = {}) => {
      if (path.startsWith('/tasks?')) return json(envelope([], { can_edit: true }))
      if (path === '/warehouses') return json({ data: [{ id: 3, code: 'WH3', name: '东库' }] })
      if (path === '/warehouses/3/locations') return json({ data: [{ id: 4, code: 'A-02' }] })
      if (path.startsWith('/stock?')) return json(envelope([stock], { can_count: true }))
      const body = JSON.parse(options.body)
      writes.push({ path, ...body })
      return path.endsWith('/count-preview') ? json({ book_quantity: '10.25', diff: '-0.25', baseline_version: 'a'.repeat(64) }) : json({ success: true })
    })
    click('库位与盘点')
    await shows('WH3')
    enter('仓库', '3')
    await vi.waitFor(() => expect(field('库位').disabled).toBe(false))
    enter('库位', '4')
    await shows('9.25')
    expect(request.mock.calls.at(-1)[0]).toContain('warehouse_id=3&location_id=4')
    click('盘点')
    enter('实盘数量', '9.99')
    click('预览差异')
    await shows('确认盘点并提交 ERP')
    enter('实盘数量', '10.00')
    expect(root.textContent).not.toContain('确认盘点并提交 ERP')
    click('预览差异')
    await shows('账面数量 10.25，实盘 10.00')
    click('确认盘点并提交 ERP')
    await shows('ERP 已确认盘点')
    expect(writes).toEqual([
      { path: '/stock/13/count-preview', actual_quantity: '9.99' },
      { path: '/stock/13/count-preview', actual_quantity: '10.00' },
      { path: '/stock/13/count', actual_quantity: '10.00', baseline_version: 'a'.repeat(64), request_id: expect.stringMatching(/^[\da-f-]{36}$/) },
    ])
    click('仓储作业')
    await shows('当前筛选下没有仓储作业')
    expect(root.textContent).not.toContain('A-02')
  })

  it('hides stock counting when the operator can dispatch but lacks the inventory count permission', async () => {
    start(async path => {
      if (path.startsWith('/tasks?')) return json(envelope([], { can_edit: true }))
      if (path === '/warehouses') return json({ data: [] })
      return json(envelope([{ ...source, id: 13, available_quantity: '9.25', reserved_quantity: '1' }], { can_edit: true, can_count: false }))
    })
    click('库位与盘点')
    await shows('9.25')
    expect([...root.querySelectorAll('button')].map(b => b.textContent)).not.toContain('盘点')
  })

  it('retains a pending approval reference without claiming posting and clears the stock screen after denial', async () => {
    let canAccess = true
    start(async path => {
      if (!canAccess) return json({}, 403)
      if (path.startsWith('/tasks?')) return json(envelope([], { can_edit: true }))
      if (path === '/warehouses') return json({ data: [] })
      if (path.startsWith('/stock?')) return json(envelope([{ ...source, id: 13, reserved_quantity: '1', available_quantity: '9.25' }], { can_count: true }))
      if (path.endsWith('/count-preview')) return json({ book_quantity: '10.25', diff: '-0.25', baseline_version: 'b'.repeat(64) })
      return json({ success: false, pending_approval: true, approval_request_id: 'AP-709', message: '等待审批' }, 202)
    })
    click('库位与盘点')
    await shows('9.25')
    click('盘点')
    enter('实盘数量', '10')
    click('预览差异')
    await shows('确认盘点并提交 ERP')
    click('确认盘点并提交 ERP')
    await shows('AP-709')
    expect(root.textContent).not.toContain('ERP 已确认盘点')
    canAccess = false
    click('查询库存')
    await shows('仓储权限已变更')
    expect(root.textContent).not.toContain('纸箱')
  })

  it('discards late data when the host switches account or unmounts the module', async () => {
    let resolve
    start(() => new Promise(done => { resolve = done }))
    controller.abort()
    resolve(json(envelope([assigned], { can_edit: true })))
    await Promise.resolve()
    expect(root.textContent).toBe('')
  })

  it('rejects over-reporting at maximum ERP precision without converting the input to a float', async () => {
    const row = { ...assigned, expected_quantity: '99999999999999.9998' }
    const request = start(async path => path === '/tasks/8' ? json(row) : json(envelope([row], { can_edit: true })))
    await shows('林一')
    click('作业 #8')
    await shows('作业 #8 · 待报工')
    enter('实作数量', '99999999999999.9999')
    click('提交作业记录')
    expect(field('实作数量').checkValidity()).toBe(false)
    expect(request).toHaveBeenCalledTimes(2)
  })
})
