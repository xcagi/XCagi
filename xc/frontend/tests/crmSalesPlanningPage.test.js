import { expect, it, vi } from 'vitest'
import { mount } from '../../mods/system/xcagi-crm-sales-planning/frontend/runtime/index.js'

it('修订时携带读到的版本；保存后读取汇总，撤去编辑权后仅显示历史', async () => {
  const root = document.createElement('main')
  let updated = false
  const request = vi.fn(async (path, init) => {
    if (init.method === 'POST') {
      expect(path).toMatch(/\/opportunities\/7$/)
      expect(JSON.parse(init.body)).toEqual({base_version: 2, amount: '160.25', note: '客户追加需求'})
      updated = true
      return {ok: true, json: async () => ({version: 3})}
    }
    const row = {opportunity_id: 7, name: '门店采购', amount: updated ? '160.25' : '110.00', version: updated ? 3 : 2}
    return {ok: true, json: async () => ({
      target: {amount: '200.00', version: 1}, forecast: row.amount, gap: updated ? '39.75' : '90.00',
      records: [row], total: 1, can_edit: !updated,
    })}
  })
  const unmount = await mount(root, {request, signal: new AbortController().signal})
  const find = text => [...root.querySelectorAll('button')].find(b => b.textContent === text)
  await vi.waitFor(() => expect(find('修订')).toBeDefined())
  find('修订').click()
  await vi.waitFor(() => expect(root.querySelector('form')).toBeTruthy())
  const form = root.querySelector('form')
  form.querySelector('input').value = '160.25'
  form.querySelector('textarea').value = '客户追加需求'
  form.dispatchEvent(new Event('submit', {cancelable: true}))
  await vi.waitFor(() => expect(root.textContent).toContain('39.75'))
  expect(find('修订')).toBeUndefined()
  expect(find('历史')).toBeDefined()
  unmount()
  expect(root.childElementCount).toBe(0)
})
