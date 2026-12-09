import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import Workspace from './TechnologyBusinessWorkspace.vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'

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

const researchConfig = { name: '科研工作区', entities: [{
  id: 'subjects', label: '课题', fields: [], statuses: ['proposed', 'approved', 'closed'],
  metrics: {}, correct_premature_closure: true,
}] }
const legacySubject = {
  code: 'S1', data: {}, metrics: {}, stage: 2, status: 'closed', revision: 3, can_correct_closure: true,
}

it('requires explicit owner confirmation and renders only the persisted correction outcome', async () => {
  const fetch = vi.mocked(apiFetch)
  fetch.mockReset()
  const reason = '核对原始实验后批准纠正提前结题'
  const receipt = {
    command: { reason }, approved_by: 7, approved_at: '2026-12-09T00:00:00Z',
    original_record: { revision: 3 }, restored_revision: 4,
  }
  const corrected = {
    ...legacySubject, stage: 1, status: 'approved', revision: 4,
    can_correct_closure: false, closure_correction: receipt,
  }
  fetch.mockResolvedValueOnce(Response.json(researchConfig))
    .mockResolvedValueOnce(Response.json({ records: [legacySubject], next_after: null }))
    .mockResolvedValueOnce(Response.json({ detail: '须由当前企业主批准历史纠正' }, { status: 403 }))
    .mockResolvedValueOnce(Response.json(corrected))
    .mockResolvedValueOnce(Response.json({ records: [corrected], next_after: null }))
  const wrapper = mount(Workspace, { props: { modId: 'research-technology-industry' } })
  try {
    await flushPromises()
    await wrapper.get('tbody button').trigger('click')
    const form = wrapper.get('.closure-correction-form')
    expect(form.get('button').attributes('disabled')).toBeDefined()
    await form.get('textarea').setValue(reason)
    await form.trigger('submit')
    await flushPromises()
    expect(fetch).toHaveBeenCalledTimes(2)
    await form.get('input[type="checkbox"]').setValue(true)
    await form.trigger('submit')
    await flushPromises()
    expect(fetch.mock.calls[2][0]).toBe('/api/mod/research-technology-industry/workspace/subjects/S1/correct-closure')
    expect(JSON.parse(fetch.mock.calls[2][1]!.body as string)).toEqual({ revision: 3, reason, confirmed: true })
    expect(wrapper.get('[role="alert"]').text()).toBe('须由当前企业主批准历史纠正')
    expect(wrapper.get('tbody td:nth-last-child(2)').text()).toBe('已结题')
    expect(wrapper.find('.closure-correction-receipt').exists()).toBe(false)
    await form.trigger('submit')
    await flushPromises()
    expect(wrapper.get('tbody td:nth-last-child(2)').text()).toBe('已批准')
    expect(wrapper.find('.closure-correction-form').exists()).toBe(false)
    expect(wrapper.get('.closure-correction-receipt').text()).toContain('批准人 7')
    expect(wrapper.get('.closure-correction-receipt').text()).toContain(reason)
    expect(wrapper.get('.closure-correction-receipt').text()).toContain('原结题版本 3')
    expect(wrapper.get('.closure-correction-receipt').text()).toContain('实验是否完成以实际验证状态为准')
  } finally {
    wrapper.unmount()
  }
})

it('does not offer a correction for a normally completed subject', async () => {
  const fetch = vi.mocked(apiFetch)
  fetch.mockReset()
  fetch.mockResolvedValueOnce(Response.json(researchConfig))
    .mockResolvedValueOnce(Response.json({ records: [{ ...legacySubject, can_correct_closure: false }], next_after: null }))
  const wrapper = mount(Workspace, { props: { modId: 'research-technology-industry' } })
  try {
    await flushPromises()
    expect(wrapper.get('tbody td:nth-last-child(2)').text()).toBe('已结题')
    expect(wrapper.find('tbody button').exists()).toBe(false)
    expect(wrapper.find('.closure-correction-form').exists()).toBe(false)
  } finally {
    wrapper.unmount()
  }
})

it('discards an unsubmitted correction approval when the account changes', async () => {
  const fetch = vi.mocked(apiFetch)
  fetch.mockReset()
  fetch.mockResolvedValueOnce(Response.json(researchConfig))
    .mockResolvedValueOnce(Response.json({ records: [legacySubject], next_after: null }))
    .mockResolvedValueOnce(Response.json(researchConfig))
    .mockResolvedValueOnce(Response.json({ records: [], next_after: null }))
  const wrapper = mount(Workspace, { props: { modId: 'research-technology-industry' } })
  try {
    await flushPromises()
    await wrapper.get('tbody button').trigger('click')
    const form = wrapper.get('.closure-correction-form')
    await form.get('textarea').setValue('已填写的旧账号纠正理由')
    await form.get('input[type="checkbox"]').setValue(true)
    productReadAccountEpoch.value++
    await flushPromises()
    expect(wrapper.find('.closure-correction-form').exists()).toBe(false)
    expect(wrapper.find('tbody tr').exists()).toBe(false)
    await form.trigger('submit')
    await flushPromises()
    expect(fetch.mock.calls.filter(([, options]) => options?.method === 'PATCH')).toHaveLength(0)
  } finally {
    wrapper.unmount()
  }
})

it.each(['success', 'post-failure', 'reload-failure'])('freezes all registration inputs and rejects a second submit: %s', async (scenario) => {
  const fetch = vi.mocked(apiFetch)
  fetch.mockReset()
  const fields = [
    { key: 'title', label: '名称', type: 'text' },
    { key: 'due_on', label: '日期', type: 'date' },
    { key: 'outcome', label: '结果', type: 'enum', choices: ['pass', 'fail'] },
  ]
  let settle!: (response: Response) => void
  const pending = new Promise<Response>(resolve => { settle = resolve })
  fetch.mockResolvedValueOnce(Response.json({ name: '工作区', entities: [{
    id: 'subjects', label: '课题', fields, statuses: ['proposed'], metrics: {},
  }] }))
    .mockResolvedValueOnce(Response.json({ records: [], next_after: null }))
    .mockReturnValueOnce(pending)
    .mockResolvedValueOnce(scenario === 'reload-failure'
      ? Response.json({ detail: '刷新失败' }, { status: 500 })
      : Response.json({ records: [], next_after: null }))
  const wrapper = mount(Workspace, { props: { modId: 'research-technology-industry' } })
  try {
    await flushPromises()
    const form = wrapper.get('form')
    const [code, title, due] = form.findAll('input')
    const outcome = form.get('select')
    await code.setValue('S1')
    await title.setValue('课题一')
    await due.setValue('2027-01-01')
    await outcome.setValue('pass')
    await form.trigger('submit')
    expect(form.findAll('input, select, button')).toHaveLength(5)
    for (const control of form.findAll('input, select, button')) {
      expect(control.attributes('disabled')).toBeDefined()
    }
    await form.trigger('submit')
    expect(fetch).toHaveBeenCalledTimes(3)
    expect(JSON.parse(fetch.mock.calls[2][1]!.body as string)).toEqual({
      code: 'S1', data: { title: '课题一', due_on: '2027-01-01', outcome: 'pass' },
    })
    settle(scenario === 'post-failure'
      ? Response.json({ detail: '登记失败' }, { status: 422 })
      : Response.json({ code: 'S1' }, { status: 201 }))
    await flushPromises()
    for (const control of form.findAll('input, select, button')) {
      expect(control.attributes('disabled')).toBeUndefined()
    }
    const failed = scenario === 'post-failure'
    expect(code.element.value).toBe(failed ? 'S1' : '')
    expect(title.element.value).toBe(failed ? '课题一' : '')
    expect(due.element.value).toBe(failed ? '2027-01-01' : '')
    expect(outcome.element.value).toBe(failed ? 'pass' : '')
    expect(fetch).toHaveBeenCalledTimes(failed ? 3 : 4)
    if (scenario !== 'success') {
      expect(wrapper.get('[role="alert"]').text()).toBe(failed ? '登记失败' : '刷新失败')
    }
  } finally {
    wrapper.unmount()
  }
})

it('keeps the cleared registration form frozen until the original reload finishes', async () => {
  const fetch = vi.mocked(apiFetch)
  fetch.mockReset()
  let finishReload!: (response: Response) => void
  fetch.mockResolvedValueOnce(Response.json(researchConfig))
    .mockResolvedValueOnce(Response.json({ records: [], next_after: null }))
    .mockResolvedValueOnce(Response.json({ code: 'S1' }, { status: 201 }))
    .mockReturnValueOnce(new Promise<Response>(resolve => { finishReload = resolve }))
  const wrapper = mount(Workspace, { props: { modId: 'research-technology-industry' } })
  try {
    await flushPromises()
    const form = wrapper.get('form')
    await form.get('input').setValue('S1')
    await form.trigger('submit')
    await flushPromises()
    expect(fetch).toHaveBeenCalledTimes(4)
    expect(form.get('input').element.value).toBe('')
    expect(form.get('input').element.disabled).toBe(true)
    expect(form.get('button').element.disabled).toBe(true)
    await form.trigger('submit')
    expect(fetch).toHaveBeenCalledTimes(4)
    finishReload(Response.json({ records: [], next_after: null }))
    await flushPromises()
    expect(form.get('input').element.disabled).toBe(false)
    await form.get('input').setValue('S2')
    expect(form.get('input').element.value).toBe('S2')
  } finally {
    wrapper.unmount()
  }
})

it.each([
  ['account', 201], ['account', 422], ['mod', 201], ['mod', 422],
] as const)('keeps a new %s draft when the old creation returns HTTP %s', async (scope, status) => {
  const fetch = vi.mocked(apiFetch)
  fetch.mockReset()
  let finishPost!: (response: Response) => void
  const config = { ...researchConfig, entities: [{
    ...researchConfig.entities[0], fields: [{ key: 'title', label: '名称', type: 'text' }],
  }] }
  fetch.mockResolvedValueOnce(Response.json(config))
    .mockResolvedValueOnce(Response.json({ records: [], next_after: null }))
    .mockReturnValueOnce(new Promise<Response>(resolve => { finishPost = resolve }))
    .mockResolvedValueOnce(Response.json(config))
    .mockResolvedValueOnce(Response.json({ records: [], next_after: null }))
  const wrapper = mount(Workspace, { props: { modId: 'research-technology-industry' } })
  try {
    await flushPromises()
    const form = wrapper.get('form')
    await form.get('input').setValue('S1')
    await form.findAll('input')[1].setValue('旧草稿')
    await form.trigger('submit')
    const oldSignal = fetch.mock.calls[2][1]!.signal!
    if (scope === 'account') productReadAccountEpoch.value++
    else await wrapper.setProps({ modId: 'software-information-industry' })
    await flushPromises()
    const nextForm = wrapper.get('form')
    expect(oldSignal.aborted).toBe(true)
    expect(nextForm.get('input').element.value).toBe('')
    await nextForm.get('input').setValue('S2')
    await nextForm.findAll('input')[1].setValue('新草稿')
    finishPost(Response.json(status === 201 ? { code: 'S1' } : { detail: '旧账号失败' }, { status }))
    await flushPromises()
    expect(fetch).toHaveBeenCalledTimes(5)
    expect(nextForm.get('input').element.value).toBe('S2')
    expect(nextForm.findAll('input')[1].element.value).toBe('新草稿')
    expect(nextForm.get('input').element.disabled).toBe(false)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  } finally {
    wrapper.unmount()
  }
})
