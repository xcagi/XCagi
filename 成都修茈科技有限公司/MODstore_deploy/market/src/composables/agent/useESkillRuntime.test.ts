import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, reactive } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'
import { useESkillRuntime } from './useESkillRuntime'
import { skillRegistry } from '../../utils/agent/agentSkillRegistry'
import { skillResult } from '../../application/butlerSkills'
import Market from '../../components/floating-agent/AdminAgentSkillMarket.vue'

const api = vi.hoisted(() => ({
  listButlerSkills: vi.fn(),
  updateButlerSkillActive: vi.fn(),
  runESkill: vi.fn(),
}))
const auth = reactive({ user: { id: 1 } })
vi.mock('../../api', () => ({ api }))
vi.mock('../../stores/auth', () => ({ useAuthStore: () => auth }))

const row = { id: 7, skill_id: 'eskill_7', name: '周报', kind: 'butler', is_active: true, can_execute: true, permission: 'execute' }
const context = { route: '/', pageTitle: '', pageSummary: '摘要', userMessage: '周报', history: [] }
const receipt = { run_id: 3, eskill_id: 7, stage: 'static', error: '', output: { eskill_result: '本周' } }
const Host = defineComponent({ setup: useESkillRuntime, render: () => null })
const lookup = () => skillRegistry.getById('remote:eskill_7')
beforeEach(() => {
  vi.resetAllMocks()
  auth.user.id = 1
})
afterEach(() => vi.useRealTimers())

describe('管家技能回执', () => {
  it('只注册本账号启用的技能，按真实协议提交输入并显示输出', async () => {
    api.listButlerSkills.mockResolvedValue({
      items: [row, { ...row, id: 8, skill_id: 'other', can_execute: false }, { ...row, id: 9, skill_id: 'disabled', is_active: false }],
    })
    const host = mount(Host)
    await flushPromises()
    expect(skillRegistry.getById('remote:other')).toBeUndefined()
    expect(skillRegistry.getById('remote:disabled')).toBeUndefined()
    api.runESkill.mockResolvedValue(receipt)
    const skill = lookup()!
    expect(await skill.execute(context, { topic: '周报' })).toMatchObject({ success: true, assistantReply: '本周' })
    expect(api.runESkill).toHaveBeenCalledWith(
      7,
      {
        input_data: {
          topic: '周报',
          args: { topic: '周报' },
          context: { route: '/', pageSummary: '摘要', userMessage: '周报' },
        },
      },
      expect.anything(),
    )
    auth.user.id = 2
    expect(lookup()).toBeUndefined()
    expect((await skill.execute(context)).success).toBe(false)
    expect(api.runESkill).toHaveBeenCalledTimes(1)
    host.unmount()
    expect(lookup()).toBeUndefined()
  })

  it.each([
    {},
    { ...receipt, eskill_id: 9 },
    { ...receipt, stage: 'static_quality_failed' },
    { ...receipt, error: 'failed' },
    { ...receipt, stage: 'rollback_or_ai_intervention' },
    { ...receipt, run_id: 0 },
    { ...receipt, output: null },
  ])('拒绝未确认的结果 %j', (data) => {
    expect(skillResult(data, 7).success).toBe(false)
  })

  it('切换账号后旧列表不能覆盖新列表，超时能结束加载', async () => {
    vi.useFakeTimers()
    let resolve!: (data: unknown) => void
    api.listButlerSkills
      .mockReturnValueOnce(
        new Promise((done) => {
          resolve = done
        }),
      )
      .mockReturnValueOnce(new Promise(() => {}))
    const host = mount(Host)
    auth.user.id = 2
    resolve({ items: [row] })
    await vi.advanceTimersByTimeAsync(12_001)
    expect(lookup()).toBeUndefined()
    expect(host.vm.loading).toBe(false)
    expect(host.vm.error).toContain('超时')
    host.unmount()
  })

  it('运行超时不重发', async () => {
    vi.useFakeTimers()
    api.listButlerSkills.mockResolvedValue({ items: [row] })
    api.runESkill.mockReturnValue(new Promise(() => {}))
    const host = mount(Host)
    await vi.advanceTimersByTimeAsync(0)
    const result = lookup()!.execute(context)
    await vi.advanceTimersByTimeAsync(210_001)
    expect(await result).toMatchObject({ success: false, message: '等待回执超时' })
    expect(api.runESkill).toHaveBeenCalledTimes(1)
    host.unmount()
  })

  it('回读不一致不显示成功，刷新后可以停用并注销技能', async () => {
    api.listButlerSkills.mockResolvedValue({ items: [row] })
    api.updateButlerSkillActive.mockResolvedValue({ ok: true, id: 7, is_active: false })
    const host = mount(Host)
    const market = mount(Market)
    await flushPromises()
    expect(lookup()).toBeDefined()
    await market.get('.skill-card button').trigger('click')
    await flushPromises()
    expect(market.text()).toContain('不一致')
    await market.get('.skill-market__toolbar button').trigger('click')
    await flushPromises()
    api.listButlerSkills.mockResolvedValue({ items: [{ ...row, is_active: false }] })
    await market.get('.skill-card button').trigger('click')
    await flushPromises()
    expect(market.get('.skill-card__status').text()).toBe('停用')
    expect(lookup()).toBeUndefined()
    market.unmount()
    host.unmount()
  })
})
