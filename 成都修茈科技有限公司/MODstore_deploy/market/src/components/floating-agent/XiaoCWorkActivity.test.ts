import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../infrastructure/http/client'
import { xiaocAdminApi, type DeliveryFollowupDetail } from '../../application/xiaocAdminApi'
import XiaoCWorkActivity from './XiaoCWorkActivity.vue'

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const detail: DeliveryFollowupDetail = {
  item: {
    ticket_id: 18,
    ticket_no: 'CS-18',
    title: '交付验收',
    stage_label: '待审批',
    expected_completion_at: null,
    following: false,
    can_follow: true,
    needs_attention: true,
    attention_reason: '有审批待处理',
    can_resume: false,
    approval_id: '18',
    approval_title: '重跑验收前的内部检查',
    approval_reason: '上次检查报告缺少签字',
  },
  events: [
    { id: 'review-18', kind: 'receipt', label: '已收到检查回执', at: '2026-11-19T00:00:00Z', status: 'verified' },
    { id: 'action-18', kind: 'action', label: '申请敏感变更', at: '2026-11-19T00:00:00Z', status: 'pending_execution' },
  ],
}

function clickButton(wrapper: Pick<VueWrapper, 'findAll'>, label: string) {
  const button = wrapper.findAll('button').find((node) => node.text().trim() === label)
  if (!button) throw new Error(`找不到按钮：${label}`)
  return button.trigger('click')
}

describe('小 C 工作动态', () => {
  it('独立审核申请不显示跟进或恢复工单的操作', async () => {
    vi.spyOn(xiaocAdminApi, 'followupDetail').mockResolvedValue({
      item: { ...detail.item, can_follow: false, can_resume: false },
      events: [],
    })
    const wrapper = mount(XiaoCWorkActivity, { props: { ticketId: 18 } })
    await flushPromises()
    expect(wrapper.text()).toContain('确认审批')
    expect(wrapper.text()).not.toContain('开始跟进')
    expect(wrapper.text()).not.toContain('继续派发')
    wrapper.unmount()
  })

  it('展示工单回执，并在用户看过审批内容且确认后提交实际审批', async () => {
    vi.spyOn(xiaocAdminApi, 'listFollowups').mockResolvedValue({ items: [detail.item] })
    vi.spyOn(xiaocAdminApi, 'followupDetail').mockResolvedValue(detail)
    const follow = vi.spyOn(xiaocAdminApi, 'follow').mockResolvedValue({
      ...detail,
      item: { ...detail.item, following: true },
    })
    const approve = vi.spyOn(xiaocAdminApi, 'approve').mockResolvedValue({
      ...detail,
      item: { ...detail.item, approval_id: null },
    })
    const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true)
    vi.stubGlobal('confirm', confirm)

    const wrapper = mount(XiaoCWorkActivity, { props: { ticketId: 18 } })
    await flushPromises()
    expect(xiaocAdminApi.followupDetail).toHaveBeenCalledWith(18)
    const timelineText = wrapper.get('.el-timeline').text().replace(/\s+/g, ' ')
    expect(timelineText).toContain('已收到检查回执 · 已核验')
    expect(timelineText).toContain('申请敏感变更 · 待执行')
    await clickButton(wrapper, '开始跟进')
    await flushPromises()
    expect(follow).toHaveBeenCalledWith(18, true)
    expect(wrapper.text()).toContain('停止跟进')
    await clickButton(wrapper, '确认审批')
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('上次检查报告缺少签字'))
    expect(approve).not.toHaveBeenCalled()
    await clickButton(wrapper, '确认审批')
    await flushPromises()
    expect(approve).toHaveBeenCalledWith(18, '18')
    expect(wrapper.text()).toContain('已记录审批')
    expect(wrapper.text()).not.toContain('已执行')
    wrapper.unmount()
  })

  it('记忆服务不可用时仍可查交付，恢复后按服务端结果保存和删除私有记忆', async () => {
    vi.spyOn(xiaocAdminApi, 'listFollowups').mockResolvedValue({ items: [detail.item] })
    vi.spyOn(xiaocAdminApi, 'listMemory')
      .mockRejectedValueOnce(new ApiError('unavailable', 503))
      .mockResolvedValue({ memories: [] })
    const entry = {
      memory_id: 'employee-pref-01',
      key: '交付口径',
      statement: '验收通过前不承诺发货日期',
      source: 'settings_ui',
      updated_at: '2026-11-19T00:00:00Z',
    }
    const save = vi.spyOn(xiaocAdminApi, 'saveMemory').mockResolvedValue({ memory: entry })
    const remove = vi.spyOn(xiaocAdminApi, 'deleteMemory').mockResolvedValue({ success: true })
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(true))

    const wrapper = mount(XiaoCWorkActivity)
    await clickButton(wrapper, '我的记忆')
    await flushPromises()
    expect(wrapper.get('[role=alert]').text()).toContain('暂时连不上记忆服务')
    await clickButton(wrapper, '交付跟进')
    await flushPromises()
    expect(wrapper.text()).toContain('交付验收')
    await clickButton(wrapper, '我的记忆')
    await flushPromises()
    await clickButton(wrapper, '新增记忆')
    await wrapper.get('input').setValue(` ${entry.key} `)
    await wrapper.get('textarea').setValue(entry.statement)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(save).toHaveBeenCalledWith({ key: entry.key, statement: entry.statement }, undefined)
    expect(wrapper.text()).toContain('你手动保存')
    await clickButton(wrapper, '删除')
    await flushPromises()
    expect(remove).toHaveBeenCalledWith(entry.memory_id)
    expect(wrapper.text()).toContain('还没有保存的记忆')
    wrapper.unmount()
  })
})

describe('小 C 工作动态恢复', () => {
  afterEach(() => vi.useRealTimers())

  it('工单正文超时后刷新同一张工单，不退回列表或接纳旧响应', async () => {
    vi.useFakeTimers()
    let finish!: (response: string) => void
    const fetch = vi.fn().mockResolvedValueOnce({
      ok: true, status: 200, text: () => new Promise(resolve => { finish = resolve }),
    }).mockResolvedValueOnce(new Response(JSON.stringify(detail)))
    vi.stubGlobal('fetch', fetch)
    const wrapper = mount(XiaoCWorkActivity, { props: { ticketId: 18 } })
    await vi.advanceTimersByTimeAsync(12_000)
    expect(wrapper.text()).toContain('超时')
    expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
    await clickButton(wrapper, '刷新')
    await flushPromises()
    expect(fetch.mock.calls[1][0]).toMatch(/delivery-followups\/18$/)
    finish(JSON.stringify({ ...detail, item: { ...detail.item, title: '旧响应' } }))
    await flushPromises()
    expect(wrapper.text()).toContain('交付验收')
    expect(wrapper.text()).not.toContain('旧响应')
    wrapper.unmount()
  })

  it.each([detail.item, { ...detail.item, ticket_id: 19, approval_id: null }, { ...detail.item, approval_id: undefined }])(
    '审批回执未核实不报成功也不再次写入 %#', async item => {
      vi.stubGlobal('confirm', () => true)
      const read = vi.spyOn(xiaocAdminApi, 'followupDetail').mockResolvedValue(detail)
      const approve = vi.spyOn(xiaocAdminApi, 'approve').mockResolvedValue({ ...detail, item } as DeliveryFollowupDetail)
      const wrapper = mount(XiaoCWorkActivity, { props: { ticketId: 18 } })
      await flushPromises()
      await clickButton(wrapper, '确认审批')
      await flushPromises()
      expect(wrapper.text()).not.toContain('已记录审批')
      expect(wrapper.text()).toContain('未确认')
      expect(wrapper.text()).toContain('CS-18')
      await clickButton(wrapper, '确认审批')
      expect(approve).toHaveBeenCalledTimes(1)
      await clickButton(wrapper, '刷新')
      await flushPromises()
      expect(read).toHaveBeenCalledTimes(2)
      wrapper.unmount()
    },
  )

  it('派发超时后只能刷新，切换工单不会重发或沿用旧回执', async () => {
    vi.useFakeTimers()
    const first = { ...detail, item: { ...detail.item, can_resume: true } }
    const next = { ...detail, item: { ...detail.item, ticket_id: 19, ticket_no: 'CS-19' } }
    const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify(first)))
      .mockReturnValueOnce(new Promise(() => {})).mockResolvedValueOnce(new Response(JSON.stringify(next)))
    vi.stubGlobal('fetch', fetch)
    const wrapper = mount(XiaoCWorkActivity, { props: { ticketId: 18 } })
    await flushPromises()
    await clickButton(wrapper, '继续派发')
    await vi.advanceTimersByTimeAsync(30_000)
    expect(wrapper.text()).toContain('未确认')
    await clickButton(wrapper, '继续派发')
    expect(fetch).toHaveBeenCalledTimes(2)
    await wrapper.setProps({ ticketId: 19 })
    await flushPromises()
    expect(wrapper.text()).toContain('CS-19')
    expect(wrapper.text()).not.toContain('CS-18')
    wrapper.unmount()
  })

  it('保存记忆超时保留草稿，核对已保存内容时不重复提交', async () => {
    vi.useFakeTimers()
    vi.spyOn(xiaocAdminApi, 'listFollowups').mockResolvedValue({ items: [] })
    const entry = { key: '验收', statement: '核对回执', memory_id: 'm1', source: 'settings_ui', updated_at: '' }
    const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ memories: [] })))
      .mockReturnValueOnce(new Promise(() => {}))
      .mockResolvedValueOnce(new Response(JSON.stringify({ memories: [entry] })))
    vi.stubGlobal('fetch', fetch)
    const wrapper = mount(XiaoCWorkActivity)
    await clickButton(wrapper, '我的记忆')
    await flushPromises()
    await clickButton(wrapper, '新增记忆')
    await wrapper.get('input').setValue(entry.key)
    await wrapper.get('textarea').setValue(entry.statement)
    await wrapper.get('form').trigger('submit')
    await vi.advanceTimersByTimeAsync(30_000)
    expect(wrapper.text()).toContain('未确认')
    expect(wrapper.get('textarea').element.value).toBe(entry.statement)
    await wrapper.get('form').trigger('submit')
    expect(fetch).toHaveBeenCalledTimes(2)
    await clickButton(wrapper, '核对记忆')
    await flushPromises()
    expect(fetch.mock.calls[2][1].method).toBe('GET')
    expect(wrapper.find('form').exists()).toBe(false)
    expect(wrapper.text()).toContain(entry.statement)
    wrapper.unmount()
  })
})

it('跟进状态未变化时，刷新失败也不重新开放写入', async () => {
  const read = vi.spyOn(xiaocAdminApi, 'followupDetail').mockResolvedValueOnce(detail)
    .mockRejectedValueOnce(new Error('网络断开')).mockResolvedValue(detail)
  const follow = vi.spyOn(xiaocAdminApi, 'follow').mockResolvedValue(detail)
  const wrapper = mount(XiaoCWorkActivity, { props: { ticketId: 18 } })
  await flushPromises()
  await clickButton(wrapper, '开始跟进')
  await flushPromises()
  expect(wrapper.text()).toContain('未确认')
  await clickButton(wrapper, '刷新')
  await flushPromises()
  await clickButton(wrapper, '开始跟进')
  expect(follow).toHaveBeenCalledTimes(1)
  await clickButton(wrapper, '刷新')
  await flushPromises()
  expect(read).toHaveBeenCalledTimes(3)
  expect(wrapper.find('[role=alert]').exists()).toBe(false)
  wrapper.unmount()
})

it('删除未确认时保留记忆，刷新后按服务端记录更新', async () => {
  vi.stubGlobal('confirm', () => true)
  vi.spyOn(xiaocAdminApi, 'listFollowups').mockResolvedValue({ items: [] })
  const entry = { key: '验收', statement: '核对回执', memory_id: 'm1', source: 'settings_ui', updated_at: '' }
  vi.spyOn(xiaocAdminApi, 'listMemory').mockResolvedValueOnce({ memories: [entry] }).mockResolvedValue({ memories: [] })
  const remove = vi.spyOn(xiaocAdminApi, 'deleteMemory').mockRejectedValue(new Error('断开'))
  const wrapper = mount(XiaoCWorkActivity)
  await clickButton(wrapper, '我的记忆')
  await flushPromises()
  await clickButton(wrapper, '删除')
  await flushPromises()
  expect(wrapper.text()).toContain('未确认')
  expect(wrapper.text()).toContain(entry.statement)
  await clickButton(wrapper, '删除')
  expect(remove).toHaveBeenCalledTimes(1)
  await clickButton(wrapper, '刷新')
  await flushPromises()
  expect(wrapper.text()).toContain('还没有保存的记忆')
  wrapper.unmount()
})
