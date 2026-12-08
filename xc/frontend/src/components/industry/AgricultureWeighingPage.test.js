import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import Weighing from '../../../../mods/industry/agriculture-planting-industry/frontend/views/Weighing.vue'

vi.mock('@/utils/apiBase', () => ({ apiFetch: vi.fn() }))

const row = { code: 'D-1', subject: '茶叶', unit: '千克', expected: '10', outstanding: '10', revision: 1, receipts: [] }
const receipt = { code: 'R-1', evidence: 'SCALE-1', accepted: '6', rejected: '1', reason: '破损', recorded_at: '2026-01-01' }
const updated = { ...row, outstanding: '3', revision: 2, receipts: [receipt] }
let page

beforeEach(() => {
  apiFetch.mockReset()
  page = mount(Weighing)
})
afterEach(() => page.unmount())

async function openRow() {
  apiFetch.mockResolvedValueOnce(Response.json(row))
  await page.get('input').setValue(row.code)
  await page.get('form').trigger('submit')
  await flushPromises()
}

async function fillReceipt() {
  const form = page.get('article form')
  const inputs = form.findAll('input')
  for (const [index, value] of ['R-1', 'SCALE-1', '9', '2', '1', '破损'].entries()) {
    await inputs[index].setValue(value)
  }
  return form
}

it('uses valid browser patterns for both identifiers and preserves hyphenated codes', async () => {
  await openRow()
  const identifiers = page.findAll('input[pattern]')
  expect(identifiers).toHaveLength(2)
  for (const input of identifiers) {
    const pattern = new RegExp('^(?:' + input.attributes('pattern') + ')$', 'v')
    expect(pattern.test('A-1_b')).toBe(true)
    expect(pattern.test('A/1')).toBe(false)
  }
})

it('retries the same receipt after an uncertain write and confirms only the matching readback', async () => {
  await openRow()
  const form = await fillReceipt()
  apiFetch.mockRejectedValueOnce(new Error('connection closed'))
  await form.trigger('submit')
  await flushPromises()
  expect(page.get('[role="alert"]').text()).toContain('未确认')
  const firstBody = apiFetch.mock.calls[1][1].body

  apiFetch.mockResolvedValueOnce(Response.json(updated, { status: 201 }))
    .mockResolvedValueOnce(Response.json({ ...updated, receipts: [{ ...receipt, evidence: 'SCALE-2' }] }))
  await form.trigger('submit')
  await flushPromises()
  expect(page.get('[role="alert"]').text()).toContain('原凭证读回不一致')
  expect(page.find('[role="status"]').exists()).toBe(false)
  expect(apiFetch.mock.calls[2][1].body).toBe(firstBody)

  apiFetch.mockResolvedValueOnce(Response.json(updated, { status: 201 })).mockResolvedValueOnce(Response.json(updated))
  await form.trigger('submit')
  await flushPromises()
  expect(page.get('[role="status"]').text()).toContain('已登记')
  expect(apiFetch.mock.calls[4][1].body).toBe(firstBody)
  expect(JSON.parse(firstBody)).toEqual({ code: 'R-1', evidence: 'SCALE-1', accepted: '6', rejected: '1', reason: '破损', revision: 1 })
})

it('surfaces a conflict and clears the old identity before a pending response arrives', async () => {
  await openRow()
  const form = await fillReceipt()
  apiFetch.mockResolvedValueOnce(Response.json({ detail: '单据已变更' }, { status: 409 }))
  await form.trigger('submit')
  await flushPromises()
  expect(page.get('[role="alert"]').text()).toContain('单据已变更')
  expect(page.find('[role="status"]').exists()).toBe(false)

  let resolveRequest
  apiFetch.mockImplementationOnce(() => new Promise(resolve => { resolveRequest = resolve }))
  await form.trigger('submit')
  const signal = apiFetch.mock.lastCall[1].signal
  productReadAccountEpoch.value++
  resolveRequest(Response.json(updated, { status: 201 }))
  await flushPromises()
  expect(signal.aborted).toBe(true)
  expect(page.get('input').element.value).toBe('')
  expect(page.find('article').exists()).toBe(false)
  expect(page.find('[role="status"]').exists()).toBe(false)
  expect(apiFetch).toHaveBeenCalledTimes(3)
})
