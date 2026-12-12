import { afterEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import agentRunsApi, { type AgentRun } from '@/api/agentRuns'
import { invalidateEnterpriseSessionCache } from '@/utils/authSessionCache'
import QueuedTaskFeedback from './QueuedTaskFeedback.vue'

enableAutoUnmount(afterEach)
const props = { runId: 'parent', turnId: 'original-turn', scopeKey: 'account-a:room' }
const run = (status: string) => ({ run_id: props.runId, status }) as AgentRun
function receipt(requestId: string) {
  return { success: true, data: run('queued'), feedback_receipt: { request_id: requestId, event_id: 'evt1' } }
}
async function form() {
  const wrapper = mount(QueuedTaskFeedback, { props })
  await wrapper.get('button').trigger('click')
  await wrapper.get('textarea').setValue('改用中文')
  return wrapper
}
afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.clear()
})

describe('explicit feedback for the original queued turn', () => {
  it('requires a matching receipt and rereads the original run after a 202', async () => {
    const send = vi.spyOn(agentRunsApi, 'sendQueuedFeedback').mockImplementation(async (_run, _turn, _message, id) => receipt(id))
    const read = vi.spyOn(agentRunsApi, 'getRun').mockResolvedValue({ success: true, data: run('running') })
    const wrapper = await form()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(send).toHaveBeenCalledExactlyOnceWith('parent', 'original-turn', '改用中文', expect.stringMatching(/^feedback_/))
    expect(read).toHaveBeenCalledExactlyOnceWith('parent', expect.any(AbortSignal))
    expect(wrapper.text()).toContain('原任务已收到补充')
    expect(wrapper.find('form').exists()).toBe(false)
    expect(wrapper.get('button').text()).toBe('补充原任务')
  })

  it('uses the host code-point limit without truncating pasted feedback', async () => {
    const send = vi.spyOn(agentRunsApi, 'sendQueuedFeedback').mockImplementation(async (_run, _turn, _message, id) => receipt(id))
    vi.spyOn(agentRunsApi, 'getRun').mockResolvedValue({ success: true, data: run('running') })
    const wrapper = await form()
    const input = wrapper.get('textarea')
    const boundary = '𠮷'.repeat(15_999) + '好'
    expect(input.attributes('maxlength')).toBeUndefined()
    await input.setValue(boundary + '字')
    expect(wrapper.get('[role="alert"]').text()).toContain('16000')
    expect(wrapper.get('button[type="submit"]').element).toHaveProperty('disabled', true)
    await wrapper.get('form').trigger('submit')
    expect(send).not.toHaveBeenCalled()
    expect(sessionStorage.length).toBe(0)

    await input.setValue(boundary)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(wrapper.get('button[type="submit"]').element).toHaveProperty('disabled', false)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(send).toHaveBeenCalledExactlyOnceWith('parent', 'original-turn', boundary, expect.stringMatching(/^feedback_/))
  })

  it('shows a 409 without starting another turn, then rereads the current state', async () => {
    const send = vi.spyOn(agentRunsApi, 'sendQueuedFeedback').mockRejectedValue({ status: 409 })
    const read = vi.spyOn(agentRunsApi, 'getRun').mockResolvedValue({ success: true, data: run('paused') })
    const wrapper = await form()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(read).toHaveBeenCalledExactlyOnceWith('parent', expect.any(AbortSignal))
    expect(send).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('未取得反馈回执')
    expect(wrapper.text()).not.toContain('已收到')
    expect(wrapper.find('form').exists()).toBe(false)
  })

  it('can recheck a lost status after a conflict without sending feedback again', async () => {
    const send = vi.spyOn(agentRunsApi, 'sendQueuedFeedback').mockRejectedValueOnce({ status: 409 })
      .mockImplementationOnce(async (_run, _turn, _text, id) => receipt(id))
    const read = vi.spyOn(agentRunsApi, 'getRun').mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ success: true, data: { ...run('running'), run_id: 'other' } })
      .mockResolvedValue({ success: true, data: run('running') })
    const wrapper = await form()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('重新核对原任务')
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(wrapper.find('form').exists()).toBe(false)
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(read).toHaveBeenCalledTimes(3)
    expect(send).toHaveBeenCalledOnce()
    expect(wrapper.get('textarea').element.value).toBe('改用中文')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(send.mock.calls[1]).toEqual(send.mock.calls[0])
    expect(wrapper.text()).toContain('原任务已收到补充')
  })

  it('stops rechecking a conflict if the status read loses access', async () => {
    vi.spyOn(agentRunsApi, 'sendQueuedFeedback').mockRejectedValueOnce({ status: 409 })
    vi.spyOn(agentRunsApi, 'getRun').mockResolvedValueOnce({ success: true, data: run('unknown') })
      .mockRejectedValueOnce({ status: 403 })
    const wrapper = await form()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(wrapper.find('button').exists()).toBe(false)
  })

  it('drops the read-only conflict check when the original session expires', async () => {
    vi.spyOn(agentRunsApi, 'sendQueuedFeedback').mockRejectedValueOnce({ status: 409 })
    const read = vi.spyOn(agentRunsApi, 'getRun').mockRejectedValueOnce(new Error('offline'))
    const wrapper = await form()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('重新核对原任务')
    invalidateEnterpriseSessionCache()
    await flushPromises()
    expect(wrapper.find('button').exists()).toBe(false)
    expect(read).toHaveBeenCalledOnce()
  })

  it.each([401, 403, 404])('does not offer a conflict recheck after %i', async status => {
    vi.spyOn(agentRunsApi, 'sendQueuedFeedback').mockRejectedValueOnce({ status })
    vi.spyOn(agentRunsApi, 'getRun').mockRejectedValueOnce(new Error('offline'))
    const wrapper = await form()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('button').exists()).toBe(false)
  })

  it('releases a stalled submission and keeps its identity even when the receipt arrives late', async () => {
    vi.useFakeTimers()
    try {
      let finish!: (value: ReturnType<typeof receipt>) => void
      const send = vi.spyOn(agentRunsApi, 'sendQueuedFeedback')
        .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
        .mockImplementationOnce(async (_run, _turn, _text, id) => receipt(id))
      vi.spyOn(agentRunsApi, 'getRun').mockResolvedValue({ success: true, data: run('running') })
      const wrapper = await form()
      await wrapper.get('form').trigger('submit')
      await vi.advanceTimersByTimeAsync(15_000)
      expect(wrapper.get('button[type="submit"]').element).toHaveProperty('disabled', false)
      expect(send).toHaveBeenCalledOnce()
      const id = send.mock.calls[0][3]
      finish(receipt(id))
      await vi.advanceTimersByTimeAsync(0)
      expect(wrapper.text()).toContain('未读到反馈回执')
      expect(wrapper.text()).not.toContain('已收到')
      expect(Object.values(sessionStorage)).toContain(id)
      await wrapper.get('form').trigger('submit')
      await vi.advanceTimersByTimeAsync(0)
      expect(send.mock.calls[1]).toEqual(send.mock.calls[0])
      expect(wrapper.text()).toContain('原任务已收到补充')
      expect(sessionStorage.length).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps a blank event ID unconfirmed even when the run and request match', async () => {
    const send = vi.spyOn(agentRunsApi, 'sendQueuedFeedback').mockImplementation(async (_run, _turn, _text, id) => ({
      ...receipt(id), feedback_receipt: { request_id: id, event_id: '   ' },
    }))
    vi.spyOn(agentRunsApi, 'getRun').mockResolvedValue({ success: true, data: run('running') })
    const wrapper = await form()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('未读到反馈回执')
    expect(Object.values(sessionStorage)).toContain(send.mock.calls[0][3])
  })

  it('restores the same retry ID after remount without storing the submitted text', async () => {
    const send = vi.spyOn(agentRunsApi, 'sendQueuedFeedback')
      .mockRejectedValueOnce(new TypeError('connection lost'))
      .mockImplementation(async (_run, _turn, _message, id) => receipt(id))
    vi.spyOn(agentRunsApi, 'getRun').mockResolvedValue({ success: true, data: run('queued') })
    const first = await form()
    await first.get('form').trigger('submit')
    await flushPromises()
    expect(first.text()).toContain('可用原内容重试')
    expect(Object.values(sessionStorage)).not.toContain('改用中文')
    first.unmount()
    const retry = await form()
    await retry.get('form').trigger('submit')
    await flushPromises()
    expect(send.mock.calls[1]).toEqual(send.mock.calls[0])
    expect(retry.text()).toContain('原任务已收到补充')
    expect(sessionStorage.length).toBe(0)
  })

  it('treats a generic success or a mismatched receipt as unconfirmed', async () => {
    vi.spyOn(agentRunsApi, 'sendQueuedFeedback').mockResolvedValue(receipt('another-request'))
    vi.spyOn(agentRunsApi, 'getRun').mockRejectedValue(new Error('offline'))
    const wrapper = await form()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('未读到反馈回执')
    expect(wrapper.text()).toContain('暂时无法读取')
    expect(wrapper.text()).not.toContain('已收到')
  })
})

it('retries the same version and accepts only a receipt for that exact file', async () => {
  const version = { run_id: 'child', artifact_id: 'file', sha256: 'a'.repeat(64) }
  const send = vi.spyOn(agentRunsApi, 'sendQueuedFeedback')
    .mockImplementationOnce(async (_run, _turn, _text, id) => ({
      ...receipt(id), feedback_receipt: { ...receipt(id).feedback_receipt, artifact_version: { ...version, sha256: 'b'.repeat(64) } },
    }))
    .mockImplementationOnce(async (_run, _turn, _text, id) => ({
      ...receipt(id), feedback_receipt: { ...receipt(id).feedback_receipt, artifact_version: version },
    }))
  vi.spyOn(agentRunsApi, 'getRun').mockResolvedValue({ success: true, data: run('running') })
  for (let attempt = 0; attempt < 2; attempt++) {
    const wrapper = mount(QueuedTaskFeedback, { props: { ...props, artifactVersion: version } })
    await wrapper.get('button').trigger('click')
    await wrapper.get('textarea').setValue('只修改这份表')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain(attempt === 0 ? '未读到反馈回执' : '原任务已收到补充')
    wrapper.unmount()
  }
  expect(send.mock.calls[0]).toEqual(['parent', 'original-turn', '只修改这份表', expect.any(String), version])
  expect(send.mock.calls[1]).toEqual(send.mock.calls[0])
})

it('releases a stalled status read without replaying feedback or accepting late status', async () => {
  vi.useFakeTimers()
  try {
    const send = vi.spyOn(agentRunsApi, 'sendQueuedFeedback').mockRejectedValue(new Error('offline'))
    let finish!: (response: { success: boolean; data: AgentRun }) => void
    const read = vi.spyOn(agentRunsApi, 'getRun').mockReturnValue(new Promise<{ success: boolean; data: AgentRun }>(resolve => { finish = resolve }))
    const wrapper = await form()
    await wrapper.get('form').trigger('submit')
    await vi.advanceTimersByTimeAsync(12_000)
    expect(wrapper.get('button[type="submit"]').element).toHaveProperty('disabled', false)
    expect(read.mock.calls[0][1]?.aborted).toBe(true)
    expect(wrapper.text()).toContain('暂时无法读取')
    finish({ success: true, data: run('completed') })
    await vi.advanceTimersByTimeAsync(0)
    expect(wrapper.text()).not.toContain('当前状态')
    expect(send).toHaveBeenCalledTimes(1)
    expect(Object.values(sessionStorage)).toContain(send.mock.calls[0][3])
  } finally {
    vi.useRealTimers()
  }
})
