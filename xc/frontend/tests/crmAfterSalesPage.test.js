import { describe, expect, it, vi } from 'vitest'
import { mount } from '../../mods/system/xcagi-crm-after-sales/frontend/runtime/index.js'

function response(body) {
  return { ok: true, json: async () => body }
}

const ticket = {
  id: 5, customer_id: 9, customer_name: '长江设备', subject: '开机故障',
  status: 'resolved', priority: 'urgent', version: 3,
  history: [{ status: 'resolved', note: '更换电源', actor_name: '张工', at: '2026-01-01T10:00:00Z' }],
}

describe('已安装的售后工单页面', () => {
  it('从列表打开工单并保存回访结论、满意度和当前版本', async () => {
    const root = document.createElement('main')
    const request = vi.fn(async (path, init) => {
      if (path.startsWith('/tickets?')) return response({data: [ticket], total: 1, can_edit: true})
      if (path === '/tickets/5') return response(ticket)
      if (path === '/tickets/5/actions' && init.method === 'POST') {
        return response({...ticket, status: 'closed', version: 4})
      }
      throw Error(path)
    })
    const unmount = await mount(root, {request, signal: new AbortController().signal})
    await vi.waitFor(() => expect(root.textContent).toContain('开机故障'))
    root.querySelector('td button').click()
    await vi.waitFor(() => expect(root.textContent).toContain('更换电源'))
    const form = root.querySelector('form')
    form.querySelector('textarea').value = '客户已确认恢复使用'
    form.querySelectorAll('select')[1].value = 'satisfied'
    form.dispatchEvent(new Event('submit', {cancelable: true}))
    await vi.waitFor(() => expect(root.querySelector('section').textContent).toContain('已结单'))
    const payload = JSON.parse(request.mock.calls.find(([path]) => path.endsWith('/actions'))[1].body)
    expect(payload).toEqual({expected_version: 3, status: 'closed', note: '客户已确认恢复使用', satisfaction: 'satisfied'})
    unmount()
    expect(root.children).toHaveLength(0)
  })

  it('只读会话仍可查看历史', async () => {
    const root = document.createElement('main')
    const request = async (path) => response(path.startsWith('/tickets?')
      ? {data: [ticket], total: 1, can_edit: false} : ticket)
    await mount(root, {request, signal: new AbortController().signal})
    await vi.waitFor(() => expect(root.textContent).toContain('开机故障'))
    expect([...root.querySelectorAll('button')].find(button => button.textContent === '登记工单').hidden).toBe(true)
    root.querySelector('td button').click()
    await vi.waitFor(() => expect(root.textContent).toContain('更换电源'))
    expect(root.querySelector('form')).toBeNull()
  })
})
