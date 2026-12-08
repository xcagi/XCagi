import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { apiFetch } from '@/utils/apiBase'
import ConstructionBusinessWorkspace from './ConstructionBusinessWorkspace.vue'
import TechnologyBusinessWorkspace from './TechnologyBusinessWorkspace.vue'

vi.mock('@/utils/apiBase', () => ({ apiFetch: vi.fn() }))

it.each([
  {workspace: ConstructionBusinessWorkspace, modId: 'hotel-accommodation-industry', schema: 'sections', link: {ref: 'bookings'}},
  {workspace: TechnologyBusinessWorkspace, modId: 'software-information-industry', schema: 'entities', link: {target: 'projects'}},
])('keeps the selected reference across pages in $modId', async ({workspace, modId, schema, link}) => {
  const fetch = vi.mocked(apiFetch)
  fetch.mockReset()
  const record = {id: 'deliveries', label: '交付', states: [], statuses: [], metrics: {},
    fields: [{key: 'source', label: '来源编号', type: 'reference', ...link}]}
  const page = {records: [], next_after: null}
  fetch.mockResolvedValueOnce(Response.json({name: '交付', [schema]: [record]}))
    .mockResolvedValueOnce(Response.json(page))
    .mockResolvedValueOnce(Response.json({...page, next_after: 'D-100'}))
    .mockResolvedValueOnce(Response.json(page))
    .mockResolvedValueOnce(Response.json(page))
  const wrapper = mount(workspace, {props: {modId}})
  try {
    await flushPromises()
    const form = wrapper.get('form[aria-label="关联单据查询"]')
    await form.get('input').setValue('ORDER-1')
    await form.trigger('submit')
    await flushPromises()
    const base = '/api/mod/' + modId + '/workspace/deliveries'
    expect(fetch.mock.calls[2][0]).toBe(base + '?ref_field=source&ref_code=ORDER-1')
    await wrapper.findAll('button').find(button => button.text() === '加载更多')!.trigger('click')
    await flushPromises()
    expect(fetch.mock.calls[3][0]).toBe(base + '?ref_field=source&ref_code=ORDER-1&after=D-100')
    await form.get('button[type="button"]').trigger('click')
    await flushPromises()
    expect(fetch.mock.calls[4][0]).toBe(base)
  } finally {
    wrapper.unmount()
  }
})
