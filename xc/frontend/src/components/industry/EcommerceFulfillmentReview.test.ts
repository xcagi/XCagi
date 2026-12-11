import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import Review from '../../../../mods/industry/ecommerce-retail-industry/frontend/views/FulfillmentReview.vue'

vi.mock('@/utils/apiBase', () => ({ apiFetch: vi.fn() }))
const fetch = vi.mocked(apiFetch)
const record = (code: string) => ({ dispatch_code: code, source_ref: 'ERP-1', subject: '货物',
  receiver: '仓库', created_at: '2026-12-11T00:00:00', unit: '件', expected: '5',
  accepted: '3', rejected: '1', outstanding: '1' })
const page = (code = 'A001') => ({ unit_totals: [], pending_dispatches: [record(code)],
  unresolved: [], next_after: null, next_pending_after: null as string | null })
const mountReview = () => mount(Review, { global: { stubs: { RouterLink: true } } })

beforeEach(() => fetch.mockReset())

it('shows an update action for a legacy host instead of throwing or inventing an empty list', async () => {
  fetch.mockResolvedValueOnce(Response.json({ unit_totals: [], unresolved: [], next_after: null }))
  const wrapper = mountReview()
  try {
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('请更新应用后重试')
    expect(wrapper.text()).not.toContain('当前页没有待确认')
    expect(wrapper.text()).not.toContain('当前筛选的全部数量')
  } finally { wrapper.unmount() }
})

it('keeps independent pending and discrepancy cursors and resets both on an applied filter', async () => {
  fetch.mockResolvedValueOnce(Response.json({ ...page(), next_pending_after: 'A001', next_after: 7 }))
    .mockResolvedValueOnce(Response.json({ ...page('A002'), next_after: 7 }))
    .mockResolvedValueOnce(Response.json(page('A002')))
    .mockResolvedValueOnce(Response.json(page('FILTERED')))
  const wrapper = mountReview()
  try {
    await flushPromises()
    expect(wrapper.text()).toContain('交接单 A001')
    await wrapper.findAll('button').find(button => button.text() === '待确认下一页')!.trigger('click')
    await flushPromises()
    expect(fetch.mock.calls[1][0]).toContain('after=0&pending_after=A001')
    await wrapper.findAll('button').find(button => button.text() === '差异下一页')!.trigger('click')
    await flushPromises()
    expect(fetch.mock.calls[2][0]).toContain('after=7&pending_after=A001')
    await wrapper.get('input').setValue('ERP/中文')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(fetch.mock.calls[3][0]).toContain('source_ref=ERP%2F%E4%B8%AD%E6%96%87&after=0&pending_after=')
    expect(wrapper.text()).toContain('交接单 FILTERED')
  } finally { wrapper.unmount() }
})

it('drops old account rows immediately and ignores a late response after A to B to A', async () => {
  let late!: (response: Response) => void
  fetch.mockResolvedValueOnce(Response.json(page('PRIVATE-A')))
    .mockImplementationOnce(() => new Promise(resolve => { late = resolve }))
    .mockResolvedValueOnce(Response.json({ ...page(), pending_dispatches: [] }))
  const wrapper = mountReview()
  try {
    await flushPromises()
    expect(wrapper.text()).toContain('PRIVATE-A')
    productReadAccountEpoch.value++
    await nextTick()
    expect(wrapper.text()).not.toContain('PRIVATE-A')
    productReadAccountEpoch.value++
    await flushPromises()
    late(Response.json(page('LATE-B')))
    await flushPromises()
    expect(wrapper.text()).not.toContain('LATE-B')
    expect(wrapper.text()).toContain('当前页没有待确认')
    expect((fetch.mock.calls[1][1]!.signal as AbortSignal).aborted).toBe(true)
  } finally { wrapper.unmount() }
})
