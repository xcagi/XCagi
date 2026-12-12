import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import agentRunsApi, { type AgentDeliveryReview, type AgentRun, type AgentTaskSummary, type AgentVerificationReport } from '@/api/agentRuns'
import AgentTaskRuntimePanel from './AgentTaskRuntimePanel.vue'

function panelTask(version = 'one') {
  return {
    id: 'agent_task_1', type: 'agent_task', title: '核对成果', source: 'agent' as const,
    status: 'success' as const, startedAt: 1, updatedAt: 2,
    payload: {
      taskId: 'task-1', activeRunId: 'run-1', rawRunStatus: 'completed',
      attentionState: 'result_unread', resultReadVersion: version, finalOutput: { message: '核对完毕' },
    },
  }
}
const report: AgentVerificationReport = {
  protocol: 'xcagi.result-verification.v1', accepted: true, status: 'verified',
  steps: [{ call_id: 'call-1', contract_sha256: 'original', status: 'verified' }],
}
const review: AgentDeliveryReview = {
  manifest: {
    protocol: 'xcagi.delivery.v1', run_id: 'run-1', task_id: 'task-1',
    scope: { user_id: '1', tenant_id: '7', mod_id: '' }, goal_digest: 'g',
    verification_report_digest: 'v', evidence_digest: 'e', response_digest: 'r',
    result_digest: 'c'.repeat(64), generation: 1, artifacts: [], manifest_sha256: 'a'.repeat(64),
  }, acceptance: null,
}

describe('小 X 原任务成果核对', () => {
  beforeEach(() => { setActivePinia(createPinia()) })
  afterEach(() => { vi.restoreAllMocks() })

  it.each(['run', 'missing', 'protocol', 'call', 'contract', 'output', 'step', 'empty', 'unknown', 'reconciliation', 'uncertain'])('拒绝不一致的复核回执 %s', async mismatch => {
    const source = panelTask()
    const task = { ...source, status: 'blocked' as const, payload: { ...source.payload, rawRunStatus: 'blocked',
      finalOutput: { verification: { ...report, accepted: false, status: 'inconclusive' } },
    } }
    const verification = structuredClone(report)
    if (mismatch === 'protocol') verification.protocol = 'other'
    if (mismatch === 'call') verification.steps[0]!.call_id = 'call-2'
    if (mismatch === 'contract') verification.steps[0]!.contract_sha256 = 'another'
    if (mismatch === 'output') verification.steps[0]!.output_sha256 = 'changed'
    if (mismatch === 'step') verification.steps[0]!.status = 'failed'
    if (mismatch === 'empty') verification.steps = []
    const data = { run_id: mismatch === 'run' ? 'other' : 'run-1', status: mismatch === 'unknown' ? 'unknown' : 'queued' } as AgentRun
    if (mismatch === 'reconciliation') data.final_output = { reconciliation_required: true }
    if (mismatch === 'uncertain') data.outcome_uncertain = true
    vi.spyOn(agentRunsApi, 'verifyRun').mockResolvedValue({ success: true, verification, data: mismatch === 'missing' ? undefined : data })
    const wrapper = mount(AgentTaskRuntimePanel, { props: { task } })
    await wrapper.get('.agent-verification-action').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('核验已通过')
    expect(wrapper.get('.agent-result-verification [role="alert"]').text()).toContain('核对')
    expect(wrapper.emitted('refresh')).toHaveLength(1)
    wrapper.unmount()
  })

  it('重新打开任务时，步骤未通过不能显示业务成功', () => {
    const source = panelTask()
    const verification = { ...report, steps: [{ ...report.steps[0], status: 'failed' }] }
    const task = { ...source, payload: { ...source.payload, finalOutput: { verification, message: '订单已生效' } } }
    const wrapper = mount(AgentTaskRuntimePanel, { props: { task } })
    expect(wrapper.get('.agent-result-verification').attributes('data-status')).toBe('inconclusive')
    expect(wrapper.get('.agent-result-summary').text()).not.toContain('订单已生效')
    wrapper.unmount()
  })

  it.each(['request', 'result', 'notes'])('签收不匹配时须重新读取，禁止重复提交 %s', async mismatch => {
    vi.spyOn(agentRunsApi, 'getTaskDelivery').mockResolvedValue({ success: true, data: review })
    const decide = vi.spyOn(agentRunsApi, 'decideTaskDelivery').mockImplementation(async (_, body) => {
      const manifest = { ...review.manifest }
      if (mismatch === 'result') manifest.result_digest = 'b'.repeat(64)
      return { success: true, data: { manifest, acceptance: {
        ...body, request_id: mismatch === 'request' ? 'other' : body.request_id,
        notes: mismatch === 'notes' ? '其他意见' : body.notes, result_digest: manifest.result_digest,
        decided_by: '1', decided_at: '2026-12-12', repair_requested: false,
      } } }
    })
    const wrapper = mount(AgentTaskRuntimePanel, { props: { task: panelTask() } })
    await wrapper.get('.agent-delivery-review button').trigger('click')
    await flushPromises()
    const accept = wrapper.get('.agent-delivery-review .btn-success')
    await accept.trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('已签收当前成果')
    expect(accept.attributes('disabled')).toBeDefined()
    expect(decide).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('旧版已读请求不阻塞新版本，迟到结果不能解锁新请求', async () => {
    let finish!: () => void
    const mark = vi.spyOn(agentRunsApi, 'markTaskRead')
      .mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve({ success: false }) }))
      .mockImplementationOnce(() => new Promise(() => {}))
    const wrapper = mount(AgentTaskRuntimePanel, { props: { task: panelTask() } })
    await wrapper.get('[data-read-version]').trigger('click')
    await wrapper.setProps({ task: panelTask('two') })
    const next = wrapper.get('[data-read-version]')
    expect(next.attributes('disabled')).toBeUndefined()
    await next.trigger('click')
    finish()
    await flushPromises()
    expect(mark).toHaveBeenCalledTimes(2)
    expect(next.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).not.toContain('已读状态未确认')
    wrapper.unmount()
  })

  it.each(['run', 'attempt', 'success'])('已读回执不匹配时保持未读 %s', async mismatch => {
    vi.spyOn(agentRunsApi, 'markTaskRead').mockResolvedValue({
      success: mismatch === 'success' ? 'false' as unknown as boolean : true,
      data: {
        task_id: 'task-1', active_run_id: mismatch === 'run' ? 'other' : 'run-1',
        attempt: mismatch === 'attempt' ? 1 : 2, attention_state: '', result_read_version: 'one',
      } as AgentTaskSummary,
    })
    const source = panelTask()
    const task = { ...source, payload: { ...source.payload, attempt: 2 } }
    const wrapper = mount(AgentTaskRuntimePanel, { props: { task } })
    await wrapper.get('[data-read-version]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('已读状态未确认')
    expect(wrapper.emitted('refresh')).toBeUndefined()
    wrapper.unmount()
  })
})
