import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '../../mods/system/xcagi-tms/frontend/runtime/index.js'

const bill = {
  id: 3, waybill_no: 'T-001', cargo: '冷藏样品', origin: '成都', destination: '德阳',
  status: 'in_transit', version: 3, carrier: '川运', vehicle: '川A12345', history: [],
}
const response = (data, status = 200) => ({ok: status < 400, status, json: async () => data})
const cleanups = []
function start(request) {
  const root = document.createElement('div')
  document.body.append(root)
  const stop = mount(root, {request, signal: new AbortController().signal})
  cleanups.push(() => { stop(); root.remove() })
  return root
}
afterEach(() => { cleanups.splice(0).forEach(stop => stop()) })

async function click(root, label) {
  const button = await vi.waitFor(() => {
    const el = [...root.querySelectorAll('button')].find(b => b.textContent.trim() === label && !b.disabled)
    expect(el, '找不到可用按钮 ' + label + '，页面内容 ' + root.textContent).toBeTruthy()
    return el
  })
  button.click()
}
function enter(root, name, text) {
  const input = root.querySelector('[name="' + name + '"]')
  input.value = text
  input.dispatchEvent(new Event('input', {bubbles: true}))
}
async function save(root) {
  await click(root, '提交')
}

describe('TMS 已安装工作台', () => {
  it('登记运单，派车、发车、处理异常并登记签收凭证', async () => {
    let current
    const writes = []
    const request = vi.fn(async (path, init) => {
      if (path.startsWith('/waybills?')) return response({data: current ? [current] : [], total: current ? 1 : 0, can_create: true, can_edit: true})
      const body = JSON.parse(init.body)
      writes.push(body)
      if (path === '/waybills') {
        current = {...body, id: 3, version: 1, status: 'planned', history: []}
      } else {
        expect(path).toBe('/waybills/3/actions')
        expect(body.expected_version).toBe(current.version)
        const states = {dispatch: 'dispatched', depart: 'in_transit', exception: 'exception', resolve: 'in_transit', sign: 'signed'}
        current = {...current, ...body, status: states[body.action], version: current.version + 1}
        current.history = [...current.history, {...body, version: current.version, actor_name: '调度员', at: '2026-12-09T01:10:00Z'}]
      }
      return response(current)
    })
    const root = start(request)
    await click(root, '登记运单')
    await vi.waitFor(() => expect(root.querySelector('[name="waybill_no"]')).toBeTruthy())
    for (const key of ['waybill_no', 'origin', 'destination', 'cargo']) enter(root, key, bill[key])
    await save(root)
    const steps = [
      ['调度派车', 'dispatch', {carrier: '川运', vehicle: '川A12345'}],
      ['确认发车', 'depart', {}],
      ['登记异常', 'exception', {note: '道路暂时封闭'}],
      ['处理异常', 'resolve', {note: '道路已恢复通行'}],
      ['登记签收', 'sign', {recipient: '李明', proof_ref: 'POD-32'}],
    ]
    for (const [index, [caption, action, values]] of steps.entries()) {
      await click(root, caption)
      await vi.waitFor(() => expect(root.querySelector('.tms-edit')).toBeTruthy())
      for (const [key, value] of Object.entries(values)) enter(root, key, value)
      await save(root)
      await vi.waitFor(() => expect(writes[index + 1]).toEqual({action, expected_version: index + 1, ...values}))
    }
    await vi.waitFor(() => expect(root.textContent).toContain('POD-32'))
    expect(root.textContent).toContain('道路已恢复通行')
    expect(root.textContent).toContain('已签收')
    expect(root.querySelector('.tms-edit')).toBeNull()
  })

  it('仅有登记权限的账号可以创建运单，无法派车', async () => {
    let created
    const request = vi.fn(async (path, init) => {
      if (path.startsWith('/waybills?')) return response({data: created ? [created] : [], total: created ? 1 : 0, can_create: true, can_edit: false})
      expect(path).toBe('/waybills')
      created = {...JSON.parse(init.body), id: 4, status: 'planned', version: 1, history: []}
      return response(created, 201)
    })
    const root = start(request)
    await click(root, '登记运单')
    await vi.waitFor(() => expect(root.querySelector('[name=waybill_no]')).toBeTruthy())
    for (const key of ['waybill_no', 'origin', 'destination', 'cargo']) enter(root, key, bill[key])
    await save(root)
    await vi.waitFor(() => expect(root.textContent).toContain('已保存'))
    expect(root.querySelector('.tms-panel [data-state]').textContent).toBe('待调度')
    expect([...root.querySelectorAll('button')].some(el => el.textContent === '调度派车')).toBe(false)
  })

  it('仅有编辑权限的账号可以派车，没有登记入口', async () => {
    let current = {...bill, status: 'planned', version: 1}
    const request = vi.fn(async (path, init) => {
      if (path.startsWith('/waybills?')) return response({data: [current], total: 1, can_create: false, can_edit: true})
      if (path.endsWith('/actions')) {
        expect(JSON.parse(init.body)).toEqual({action: 'dispatch', expected_version: 1, carrier: bill.carrier, vehicle: bill.vehicle})
        current = {...current, status: 'dispatched', version: 2}
      }
      return response(current)
    })
    const root = start(request)
    await click(root, bill.waybill_no)
    await click(root, '调度派车')
    await vi.waitFor(() => expect(root.querySelector('[name=carrier]')).toBeTruthy())
    for (const key of ['carrier', 'vehicle']) enter(root, key, bill[key])
    await save(root)
    await vi.waitFor(() => expect(root.textContent).toContain('已保存'))
    expect(root.querySelector('.tms-panel [data-state]').textContent).toBe('待发车')
    expect([...root.querySelectorAll('button')].some(el => el.textContent === '登记运单')).toBe(false)
  })

  it('发车前取消需要原因并显示终态', async () => {
    let current = {...bill, status: 'dispatched', version: 2}
    const request = vi.fn(async (path, init) => {
      if (path.startsWith('/waybills?')) return response({data: [current], total: 1, can_create: true, can_edit: true})
      if (path.endsWith('/actions')) {
        const body = JSON.parse(init.body)
        expect(body).toEqual({action: 'cancel', expected_version: 2, note: '客户撤单'})
        current = {...current, status: 'cancelled', version: 3, history: [{...body, version: 3}]}
      }
      return response(current)
    })
    const root = start(request)
    await click(root, bill.waybill_no)
    await click(root, '取消运单')
    await vi.waitFor(() => expect(root.querySelector('[name=note]').required).toBe(true))
    enter(root, 'note', '客户撤单')
    await save(root)
    await vi.waitFor(() => expect(root.textContent).toContain('客户撤单'))
    expect(root.querySelector('.tms-panel [data-state]').textContent).toBe('已取消')
    expect(root.querySelector('.tms-edit')).toBeNull()
    expect([...root.querySelectorAll('button')].some(el => el.textContent === '确认发车')).toBe(false)
  })

  it('只读账号可以查运单和历史，无写入入口', async () => {
    const sdk = vi.fn(async path => path.startsWith('/waybills?')
      ? response({data: [bill], total: 1, can_create: false, can_edit: false}) : response(bill))
    const root = start(sdk)
    await click(root, bill.waybill_no)
    await vi.waitFor(() => expect(root.textContent).toContain('运输记录'))
    expect(root.textContent).not.toContain('登记签收')
    expect(root.textContent).not.toContain('登记运单')
    const search = root.querySelector('input[type=search]')
    search.value = '成都'
    search.dispatchEvent(new Event('input'))
    await click(root, '查询')
    await vi.waitFor(() => expect(sdk.mock.calls.some(([path]) => new URL(path, 'http://localhost').searchParams.get('q') === '成都')).toBe(true))
  })

  it('版本冲突重读最新状态，不自动重放旧操作', async () => {
    let changed = false
    const request = vi.fn(async path => {
      if (path.startsWith('/waybills?')) return response({data: [bill], total: 1, can_create: true, can_edit: true})
      if (path.endsWith('/actions')) {
        changed = true
        return response({}, 409)
      }
      return response(changed ? {...bill, status: 'signed', version: 4, recipient: '其他签收人'} : bill)
    })
    const root = start(request)
    await click(root, bill.waybill_no)
    await click(root, '登记签收')
    await vi.waitFor(() => expect(root.querySelector('[name=recipient]')).toBeTruthy())
    enter(root, 'recipient', '王明'); enter(root, 'proof_ref', 'P-7')
    await save(root)
    await vi.waitFor(() => expect(root.textContent).toContain('其他签收人'))
    expect(root.textContent).toContain('运单已变更')
    expect(root.querySelector('.tms-edit')).toBeNull()
    expect(request.mock.calls.filter(([path]) => path.endsWith('/actions'))).toHaveLength(1)
  })
})
