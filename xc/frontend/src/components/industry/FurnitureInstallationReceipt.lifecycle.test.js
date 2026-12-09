import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import InstallationReceipt from '../../../../mods/industry/home-furniture-industry/frontend/views/InstallationReceipt.vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'

vi.mock('@/utils/apiBase', () => ({ apiFetch: vi.fn() }))
vi.mock('@/utils/productReadAccountScope', () => ({ productReadAccountEpoch: ref(0) }))
vi.mock('@/components/industry/IndustryHandover.vue', () => ({ default: { template: '<div />' } }))

const row = { code: 'D1', subject: 'ROOM1 / CABINET-A', source_ref: 'OUT1', receiver: '班组1', unit: '套', expected: '10', accepted: '0', rejected: '0', outstanding: '10', revision: 1, receipts: [] }
const ok = value => ({ ok: true, json: async () => value })
const waitForAbort = signal => new Promise((_, reject) => {
  if (signal.aborted) reject(signal.reason)
  else signal.addEventListener('abort', () => reject(signal.reason), { once: true })
})
let panel

beforeEach(() => { vi.useFakeTimers(); vi.resetAllMocks(); productReadAccountEpoch.value = 0 })
afterEach(async () => { panel?.unmount(); panel = undefined; await flushPromises(); vi.useRealTimers() })

async function load() {
  panel = mount(InstallationReceipt)
  await panel.get('input').setValue('D1')
  await panel.get('form').trigger('submit')
  await flushPromises()
}

async function submit() {
  const receipt = panel.findAll('form')[1]
  const values = ['R1', 'P1', row.subject, '6', '1', '2']
  for (const [index, input] of receipt.findAll('input').entries()) await input.setValue(values[index])
  await receipt.trigger('submit')
  await flushPromises()
}

it.each(['headers', 'body'])('bounds a stalled %s read and releases the controls', async phase => {
  apiFetch.mockImplementation((_, { signal }) => phase === 'headers'
    ? waitForAbort(signal) : Promise.resolve({ ok: true, json: () => waitForAbort(signal) }))
  await load()
  expect(panel.get('button').attributes('disabled')).toBeDefined()
  await vi.advanceTimersByTimeAsync(15000)
  await flushPromises()
  expect(panel.get('[role=alert]').text()).toContain('原账本请求超时')
  expect(panel.get('button').attributes('disabled')).toBeUndefined()
  expect(apiFetch.mock.calls[0][1].signal.aborted).toBe(true)
})

it('reconciles a timed-out POST body without submitting a second receipt', async () => {
  let sent
  apiFetch.mockResolvedValueOnce(ok(row)).mockImplementationOnce((_, init) => {
    sent = JSON.parse(init.body)
    return Promise.resolve({ ok: true, json: () => waitForAbort(init.signal) })
  }).mockImplementationOnce(() => Promise.resolve(ok({ ...row, accepted: '3', rejected: '3', outstanding: '4', revision: 2, receipts: [sent] })))
  await load()
  await submit()
  expect(panel.text()).toContain('原请求待核对：R1')
  await vi.advanceTimersByTimeAsync(15000)
  await flushPromises()
  expect(panel.get('[role=status]').text()).toContain('原账本回执已核对：R1')
  expect(apiFetch).toHaveBeenCalledTimes(3)
  expect(apiFetch.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(1)
  expect(apiFetch.mock.calls[2][1].method).toBeUndefined()
})

it('cancels an old account request without exposing its late response', async () => {
  let finish
  apiFetch.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  panel = mount(InstallationReceipt)
  await panel.get('input').setValue('D1')
  await panel.get('form').trigger('submit')
  const signal = apiFetch.mock.calls[0][1].signal
  productReadAccountEpoch.value++
  finish(ok(row))
  await flushPromises()
  expect(signal.aborted).toBe(true)
  expect(panel.text()).not.toContain(row.subject)
  expect(panel.find('[role=alert]').exists()).toBe(false)
  expect(panel.get('input').element.value).toBe('')
  expect(vi.getTimerCount()).toBe(0)
})
