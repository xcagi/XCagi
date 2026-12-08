import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { apiFetch } from '@/utils/apiBase'
import IndustryHandover from './IndustryHandover.vue'

vi.mock('@/utils/apiBase', () => ({ apiFetch: vi.fn() }))

it('records the disposition on the original discrepancy and reads it back', async () => {
  const modId = 'wholesale-distribution-industry'
  const base = '/api/mod/' + modId + '/handovers'
  const workflow = {title: '经销交付', units: ['件']}
  const row = {code: 'D-1', subject: '订单', unit: '件', expected: '3', accepted: '2',
    rejected: '1', outstanding: '0', status: 'closed_with_discrepancy', unresolved_receipts: 1}
  const receipt = {code: 'R-1', evidence: 'POD1', accepted: '2', rejected: '1', reason: '缺件',
    resolution: null, recorded_at: '2026-01-01'}
  const resolution = {outcome: 'replacement_received', evidence: 'POD2', note: '补交签收'}
  const fetch = vi.mocked(apiFetch)
  const page = {workflow, records: [row], next_after: null}
  fetch.mockResolvedValueOnce(Response.json(page))
    .mockResolvedValueOnce(Response.json({...row, receipts: [receipt]}))
    .mockResolvedValueOnce(Response.json(row, {status: 201}))
    .mockResolvedValueOnce(Response.json({...row, unresolved_receipts: 0,
      receipts: [{...receipt, resolution: {...resolution, recorded_at: '2026-01-02'}}]}))
    .mockResolvedValueOnce(Response.json({...page, records: [{...row, unresolved_receipts: 0}]}))

  const wrapper = mount(IndustryHandover, {props: {modId}})
  try {
    await flushPromises()
    expect(wrapper.text()).toContain('1 笔差异待处置')
    await wrapper.get('li button').trigger('click')
    await flushPromises()
    const form = wrapper.get('article form')
    for (const [name, value] of Object.entries(resolution)) {
      await form.get(`[name="${name}"]`).setValue(value)
    }
    await form.trigger('submit')
    await flushPromises()
    expect(fetch.mock.calls[2][0]).toBe(base + '/D-1/receipts/R-1/resolution')
    expect(JSON.parse(fetch.mock.calls[2][1]!.body as string)).toEqual(resolution)
    expect(wrapper.get('article').text()).toContain('补交已签收 · POD2 · 补交签收')
    expect(wrapper.find('article form').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('笔差异待处置')
  } finally {
    wrapper.unmount()
  }
})


it('preserves exact applied filters while paging and clears them on reset', async () => {
  const modId = 'wholesale-distribution-industry'
  const base = '/api/mod/' + modId + '/handovers'
  const workflow = {title: '经销交付', source: 'ERP 出货单号', receiver: '经销商', units: ['件']}
  const row = {code: 'D-1', subject: '商品', unit: '件', status: 'open', outstanding: '3'}
  const page = {workflow, records: [row], next_after: null}
  const fetch = vi.mocked(apiFetch)
  fetch.mockClear()
  fetch.mockResolvedValueOnce(Response.json(page))
    .mockResolvedValueOnce(Response.json({...page, next_after: 'D-1'}))
    .mockResolvedValueOnce(Response.json({...page, records: [{...row, code: 'D-2'}]}))
    .mockResolvedValueOnce(Response.json(page))
  const wrapper = mount(IndustryHandover, {props: {modId}})
  try {
    await flushPromises()
    await wrapper.get('[name="source_filter"]').setValue('ERP/1')
    await wrapper.get('[name="receiver_filter"]').setValue('Dealer A')
    await wrapper.findAll('form')[1].trigger('submit')
    await flushPromises()
    expect(fetch.mock.calls[1][0]).toBe(base + '?source_ref=ERP%2F1&receiver=Dealer+A')
    await wrapper.get('[name="source_filter"]').setValue('unsubmitted')
    const more = wrapper.findAll('button').find(b => b.text() === '加载更多')!
    await more.trigger('click')
    await flushPromises()
    expect(fetch.mock.calls[2][0]).toBe(base + '?after=D-1&source_ref=ERP%2F1&receiver=Dealer+A')
    expect(wrapper.text()).toContain('D-2')
    await wrapper.get('button[type="button"]').trigger('click')
    await flushPromises()
    expect(fetch.mock.calls[3][0]).toBe(base)
    expect(wrapper.text()).not.toContain('D-2')
  } finally {
    wrapper.unmount()
  }
})
