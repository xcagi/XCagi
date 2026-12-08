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

it('keeps the original draft visible and reloads its signed replacement receipt', async () => {
  const fetch = vi.mocked(apiFetch)
  fetch.mockReset()
  const mod = 'software-information-industry'
  const draft = { code: 'old', data: {}, metrics: {}, stage: 0, status: 'prepared', revision: 1 }
  const supersession = { replacement_code: 'signed', reason: '复测通过且客户签收', recorded_at: '2026-12-08T00:00:00Z', actor_id: 7 }
  const linked = { ...draft, revision: 2, supersession }
  fetch.mockResolvedValueOnce(Response.json({ name: '工作区', entities: [{
    id: 'deliveries', label: '交付', fields: [], statuses: ['prepared', 'submitted', 'accepted'],
    metrics: {}, supersede_failed_drafts: true,
  }] }))
    .mockResolvedValueOnce(Response.json({ records: [draft], next_after: null }))
    .mockResolvedValueOnce(Response.json(linked))
    .mockResolvedValueOnce(Response.json({ records: [linked], next_after: null }))

  const wrapper = mount(Workspace, { props: { modId: mod } })
  try {
    await flushPromises()
    const form = wrapper.get('details form')
    expect(form.get('button').attributes('disabled')).toBeDefined()
    const [code, reason] = form.findAll('input')
    await code.setValue('signed')
    await reason.setValue('复测通过且客户签收')
    await form.trigger('submit')
    await flushPromises()
    expect(fetch.mock.calls[2][0]).toBe('/api/mod/software-information-industry/workspace/deliveries/old/supersede')
    expect(JSON.parse(fetch.mock.calls[2][1]!.body as string)).toEqual({
      revision: 1, replacement_code: 'signed', reason: '复测通过且客户签收',
    })
    expect(wrapper.get('tbody').text()).toContain('替代交付 signed')
    expect(wrapper.get('tbody').text()).toContain('经办人 7')
    expect(wrapper.get('tbody').text()).toContain('复测通过且客户签收')
    expect(wrapper.find('tbody button').exists()).toBe(false)
  } finally {
    wrapper.unmount()
  }
})
