import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import Workspace from './TechnologyBusinessWorkspace.vue'
import { apiFetch } from '@/utils/apiBase'

vi.mock('@/utils/apiBase', () => ({ apiFetch: vi.fn() }))

it('submits industry fields and shows a rejected transition without advancing the record', async () => {
  const url = '/api/mod/software-information-industry/workspace'
  const statuses = ['planned', 'executed', 'verified']
  const fields = [{ key: 'outcome', label: '测试结论', type: 'enum', choices: ['pass', 'fail'] }]
  const row = { code: 'T1', data: { outcome: 'fail' }, metrics: {}, status: 'executed', stage: 1, revision: 2 }
  const fetch = vi.mocked(apiFetch)
  fetch.mockResolvedValueOnce(Response.json({ name: '软件测试', entities: [{ id: 'tests', label: '测试', fields, statuses, metrics: {} }] }))
    .mockResolvedValueOnce(Response.json({ records: [], next_after: null }))
    .mockResolvedValueOnce(Response.json(row, { status: 201 }))
    .mockResolvedValueOnce(Response.json({ records: [row], next_after: null }))
    .mockResolvedValueOnce(Response.json({ detail: '业务前置条件尚未满足' }, { status: 422 }))
  const wrapper = mount(Workspace, { props: { modId: 'software-information-industry' } })
  try {
    await flushPromises()
    await wrapper.get('input').setValue('T1')
    await wrapper.get('select').setValue('fail')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(fetch.mock.calls[2][0]).toBe(url + '/tests')
    expect(JSON.parse(fetch.mock.calls[2][1]!.body as string)).toEqual({ code: 'T1', data: { outcome: 'fail' } })
    expect(wrapper.get('tbody').text()).toContain('未通过')
    await wrapper.get('tbody button').trigger('click')
    await flushPromises()
    expect(fetch.mock.calls[4][0]).toBe(url + '/tests/T1/advance')
    expect(JSON.parse(fetch.mock.calls[4][1]!.body as string)).toEqual({ revision: 2 })
    expect(wrapper.get('[role="alert"]').text()).toBe('业务前置条件尚未满足')
    expect(wrapper.get('tbody').text()).toContain('已执行')
  } finally {
    wrapper.unmount()
  }
})
