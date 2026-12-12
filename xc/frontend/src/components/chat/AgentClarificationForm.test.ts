import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AgentClarificationForm from './AgentClarificationForm.vue'
const getRun = vi.hoisted(() => vi.fn())
const receipt = (run_id: string, step_id: string) => ({
  success: true, data: { run_id, status: 'queued', steps: [{ step_id, tool_id: 'clarify', status: 'completed', output: { answer_confirmed: true } }] },
})
const answer = vi.hoisted(() => vi.fn())
const upload = vi.hoisted(() => vi.fn())
vi.mock('@/utils/chatArtifactContext', () => ({ uploadChatArtifactsDetailed: upload }))
vi.mock('@/api/agentRuns', () => ({ agentRunsApi: { answerClarification: answer, getRun } }))
const question = { step_id: 's1', question: '请提供客户', fields: [{ key: 'unit_name', label: '客户单位', type: 'string' }] }
describe('clarification form', () => {
  beforeEach(() => { answer.mockReset() })
  it('submits a numeric answer for only the missing quotation line field', async () => {
    answer.mockResolvedValue(receipt('quote-run', 'price-step'))
    const wrapper = mount(AgentClarificationForm, { props: { runId: 'quote-run', question: {
      step_id: 'price-step', question: '请补充单价', fields: [{ key: 'items.0.unit_price', label: 'A100 · 单价', type: 'number' }],
    } } })
    expect(wrapper.text()).toContain('A100 · 单价')
    await wrapper.get('input').setValue('25.5')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(answer).toHaveBeenCalledWith('quote-run', { step_id: 'price-step', parameters: { 'items.0.unit_price': 25.5 } })
  })
  it('submits only entered fields to the exact run and step', async () => {
    answer.mockResolvedValue(receipt('r1', 's1'))
    const wrapper = mount(AgentClarificationForm, { props: { runId: 'r1', question } })
    await wrapper.get('input').setValue('客户甲')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(answer).toHaveBeenCalledWith('r1', { step_id: 's1', parameters: { unit_name: '客户甲' } })
    expect(wrapper.text()).toContain('已提交')
    await wrapper.get('form').trigger('submit')
    expect(answer).toHaveBeenCalledTimes(1)
  })
  it('retains the answer and allows retry on failure', async () => {
    answer.mockRejectedValue(Object.assign(new Error('稍后重试'), { status: 400 }))
    const wrapper = mount(AgentClarificationForm, { props: { runId: 'r1', question } })
    await wrapper.get('input').setValue('客户甲')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role=alert]').text()).toBe('稍后重试')
    expect((wrapper.get('input').element as HTMLInputElement).value).toBe('客户甲')
    expect(wrapper.get('button').attributes('disabled')).toBeUndefined()
  })
})

const choiceQuestion = {
  step_id: 'finance-step',
  question: '请选择收支类型',
  fields: [{ key: 'transaction_type', label: '收支类型', type: 'string', options: ['revenue', 'expense'] }],
}

it('requires an explicit choice and sends the original enum value', async () => {
  answer.mockReset().mockResolvedValue(receipt('original', 'finance-step'))
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'original', question: choiceQuestion } })
  expect(wrapper.findAll('option').map(option => option.text())).toEqual(['请选择', 'revenue', 'expense'])
  expect((wrapper.get('select').element as HTMLSelectElement).selectedIndex).toBe(0)
  await wrapper.get('form').trigger('submit')
  expect(answer).not.toHaveBeenCalled()
  const forged = document.createElement('option')
  forged.value = 'unlisted'
  wrapper.get('select').element.appendChild(forged)
  await wrapper.get('select').setValue('unlisted')
  await wrapper.get('form').trigger('submit')
  expect(answer).not.toHaveBeenCalled()
  await wrapper.get('select').setValue('expense')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(answer).toHaveBeenCalledWith('original', { step_id: 'finance-step', parameters: { transaction_type: 'expense' } })
})

it('keeps a late response from the previous step out of the next form', async () => {
  let finish!: (value: {success: boolean}) => void
  answer.mockReset().mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'r', question: choiceQuestion } })
  await wrapper.get('select').setValue('expense')
  await wrapper.get('form').trigger('submit')
  await wrapper.setProps({ question: { ...choiceQuestion, step_id: 'next' } })
  finish({ success: true })
  await flushPromises()
  expect((wrapper.get('select').element as HTMLSelectElement).selectedIndex).toBe(0)
  expect(wrapper.get('button').attributes('disabled')).toBeUndefined()
  expect(wrapper.text()).not.toContain('已提交')
  await wrapper.get('form').trigger('submit')
  expect(answer).toHaveBeenCalledTimes(1)
})

it('clears an earlier choice when the original question receives different options', async () => {
  answer.mockReset()
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'r', question: choiceQuestion } })
  await wrapper.get('select').setValue('expense')
  await wrapper.setProps({ question: { ...choiceQuestion, fields: [{...choiceQuestion.fields[0], options: ['receipt']}] } })
  expect((wrapper.get('select').element as HTMLSelectElement).selectedIndex).toBe(0)
  await wrapper.get('form').trigger('submit')
  expect(answer).not.toHaveBeenCalled()
})

const workbook = { step_id: 'file-step', question: '请选择工作簿', fields: [
  { key: 'file_path', label: '工作簿', type: 'string', input_kind: 'workbook_upload', accept: '.xlsx', max_bytes: 256 },
] }

async function choose(wrapper: ReturnType<typeof mount>, file?: File) {
  const input = wrapper.get('input[type=file]')
  Object.defineProperty(input.element, 'files', { value: file ? [file] : [], configurable: true })
  await input.trigger('change')
}

it('submits one confirmed upload to the original run and step, then prevents repeats', async () => {
  answer.mockReset().mockResolvedValue(receipt('book-run', 'file-step'))
  upload.mockReset().mockResolvedValue([{ id: 'artifact', uploadId: 'owned-upload' }])
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'book-run', question: workbook } })
  expect(wrapper.get('input').attributes('accept')).toBe('.xlsx')
  expect(wrapper.get('button').attributes('disabled')).toBeDefined()
  await choose(wrapper, new File(['sample'], 'source.xlsx'))
  await flushPromises()
  expect(wrapper.text()).not.toContain('已提交')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(answer).toHaveBeenCalledWith('book-run', {
    step_id: 'file-step', file_upload_id: 'owned-upload', parameters: { file_path: 'owned-upload' },
  })
  await wrapper.get('form').trigger('submit')
  expect(answer).toHaveBeenCalledTimes(1)
})

it('ignores a late upload after switching the question', async () => {
  let finish!: (rows: { id: string; uploadId: string }[]) => void
  upload.mockReset().mockImplementation(() => new Promise(resolve => { finish = resolve }))
  answer.mockReset()
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'book-run', question: workbook } })
  await choose(wrapper, new File(['sample'], 'first.xlsx'))
  await wrapper.get('form').trigger('submit')
  await wrapper.setProps({ question: { ...workbook, step_id: 'new-file-step' } })
  finish([{ id: 'artifact', uploadId: 'earlier' }])
  await flushPromises()
  await wrapper.get('form').trigger('submit')
  expect(answer).not.toHaveBeenCalled()
  expect(wrapper.get('button').attributes('disabled')).toBeDefined()
})

it('blocks empty, invalid, oversize and unsuccessful workbook selections', async () => {
  answer.mockReset()
  upload.mockReset().mockResolvedValue([{ id: 'artifact-without-owned-upload' }])
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'book-run', question: workbook } })
  for (const file of [undefined, new File([], 'empty.xlsx'), new File(['row'], 'wrong.csv'),
    new File(['x'.repeat(257)], 'large.xlsx')]) {
    await choose(wrapper, file)
    await wrapper.get('form').trigger('submit')
  }
  expect(upload).not.toHaveBeenCalled()
  await choose(wrapper, new File(['sample'], 'source.xlsx'))
  await flushPromises()
  expect(wrapper.get('[role=alert]').text()).toContain('上传失败')
  await wrapper.get('form').trigger('submit')
  expect(answer).not.toHaveBeenCalled()
})

it('shows the persisted deadline and disables the same question exactly at expiry', async () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2030-01-01T00:00:00Z'))
  try {
    const due = { ...question, input_deadline: { at: '2030-01-01T00:00:01Z', wait_event: 'wait-1' } }
    const wrapper = mount(AgentClarificationForm, { props: { runId: 'r1', question: due } })
    expect(wrapper.get('time').attributes('datetime')).toBe(due.input_deadline.at)
    await wrapper.get('input').setValue('客户甲')
    await vi.advanceTimersByTimeAsync(1000)
    expect(wrapper.get('button').element.disabled).toBe(true)
    expect(wrapper.text()).toContain('已到期')
    answer.mockClear()
    await wrapper.get('form').trigger('submit')
    expect(answer).not.toHaveBeenCalled()
    wrapper.unmount()
  } finally { vi.useRealTimers() }
})

const pairQuestion = { step_id: 'join-step', question: '选择左表与右表', fields: [
  { key: 'file_paths', label: '合并工作簿', type: 'array', input_kind: 'workbook_pair', accept: '.xlsx', max_bytes: 256 },
] }

async function chooseSide(wrapper: ReturnType<typeof mount>, index: number, name: string) {
  const input = wrapper.findAll('input[type=file]')[index]
  Object.defineProperty(input.element, 'files', { value: [new File(['content'], name)], configurable: true })
  await input.trigger('change')
  await flushPromises()
}

it('requires both uploads and explicit left/right confirmation regardless of upload order', async () => {
  answer.mockReset().mockResolvedValue(receipt('original', 'join-step'))
  upload.mockReset().mockResolvedValueOnce([{ uploadId: 'right' }]).mockResolvedValueOnce([{ uploadId: 'left' }])
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'original', question: pairQuestion } })
  await chooseSide(wrapper, 1, 'receipt.xlsx')
  await wrapper.get('form').trigger('submit')
  await chooseSide(wrapper, 0, 'orders.xlsx')
  await wrapper.get('form').trigger('submit')
  expect(answer).not.toHaveBeenCalled()
  await wrapper.get('input[type=checkbox]').setValue(true)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  await wrapper.get('form').trigger('submit')
  expect(answer).toHaveBeenCalledTimes(1)
  expect(answer).toHaveBeenCalledWith('original', {
    step_id: 'join-step', parameters: { file_paths: ['left', 'right'] },
  })
})

it('never submits partial, duplicate, failed, or replaced pairs without fresh confirmation', async () => {
  answer.mockReset()
  upload.mockReset().mockResolvedValueOnce([{ uploadId: 'left' }]).mockResolvedValueOnce([])
    .mockResolvedValueOnce([{ uploadId: 'left' }]).mockResolvedValueOnce([{ uploadId: 'right' }])
    .mockResolvedValueOnce([{ uploadId: 'new' }])
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'original', question: pairQuestion } })
  await chooseSide(wrapper, 0, 'orders.xlsx')
  for (const name of ['broken.xlsx', 'same.xlsx']) {
    await chooseSide(wrapper, 1, name)
    expect(wrapper.get('button').attributes('disabled')).toBeDefined()
    await wrapper.get('form').trigger('submit')
  }
  await chooseSide(wrapper, 1, 'right.xlsx')
  await wrapper.get('input[type=checkbox]').setValue(true)
  await chooseSide(wrapper, 1, 'changed.xlsx')
  await wrapper.get('form').trigger('submit')
  expect(answer).not.toHaveBeenCalled()
})

it.each([{ success: true }, receipt('other', 's1'), receipt('r1', 'other')])('requires the original answer receipt and rechecks without posting again', async result => {
  answer.mockReset().mockResolvedValue(result)
  getRun.mockReset().mockResolvedValueOnce(receipt('other', 's1')).mockResolvedValueOnce(receipt('r1', 's1'))
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'r1', question } })
  await wrapper.get('input').setValue('客户甲')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(wrapper.text()).not.toContain('已提交')
  await wrapper.get('form').trigger('submit')
  await wrapper.get('button[type=button]').trigger('click')
  await flushPromises()
  expect(wrapper.text()).not.toContain('已提交')
  await wrapper.get('button[type=button]').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('已提交')
  expect(getRun).toHaveBeenCalledWith('r1', expect.any(AbortSignal))
  expect(answer).toHaveBeenCalledOnce()
  wrapper.unmount()
})

it('stops waiting for an upload and ignores a late upload after replacement', async () => {
  vi.useFakeTimers()
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'book-run', question: workbook } })
  try {
    let finish!: (rows: unknown[]) => void
    upload.mockReset().mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
      .mockResolvedValueOnce([{ id: 'new', uploadId: 'new' }])
    await choose(wrapper, new File(['a'], 'a.xlsx'))
    await vi.advanceTimersByTimeAsync(60_000)
    expect(wrapper.text()).not.toContain('正在上传')
    expect(wrapper.get('button').attributes('disabled')).toBeDefined()
    await choose(wrapper, new File(['b'], 'b.xlsx'))
    finish([{ id: 'old', uploadId: 'old' }])
    await vi.advanceTimersByTimeAsync(0)
    answer.mockReset().mockResolvedValue(receipt('book-run', 'file-step'))
    await wrapper.get('form').trigger('submit')
    await vi.advanceTimersByTimeAsync(0)
    expect(answer).toHaveBeenCalledExactlyOnceWith('book-run', expect.objectContaining({ file_upload_id: 'new' }))
    expect(vi.getTimerCount()).toBe(0)
  } finally {
    wrapper.unmount()
    vi.useRealTimers()
  }
})

it('keeps the original input locked until the same waiting question is verified', async () => {
  vi.useFakeTimers()
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'r1', question } })
  try {
    answer.mockReset().mockRejectedValueOnce(new Error('offline'))
    const waiting = (prompt: string) => ({ success: true, data: {
      run_id: 'r1', status: 'waiting_user', steps: [{ step_id: 's1', tool_id: 'clarify', status: 'waiting_user' }],
      final_output: { clarification: { ...question, question: prompt } },
    } })
    getRun.mockReset().mockReturnValueOnce(new Promise(() => {}))
      .mockResolvedValueOnce(waiting('另一问题')).mockResolvedValueOnce(waiting(question.question))
    await wrapper.get('input').setValue('客户甲')
    await wrapper.get('form').trigger('submit')
    await vi.advanceTimersByTimeAsync(0)
    await wrapper.get('button[type=button]').trigger('click')
    await vi.advanceTimersByTimeAsync(15_000)
    expect(wrapper.text()).toContain('无法读取')
    await wrapper.get('button[type=button]').trigger('click')
    await vi.advanceTimersByTimeAsync(0)
    expect(wrapper.get('button[type=submit]').attributes('disabled')).toBeDefined()
    await wrapper.get('button[type=button]').trigger('click')
    await vi.advanceTimersByTimeAsync(0)
    expect(wrapper.get('button[type=submit]').attributes('disabled')).toBeUndefined()
    expect(wrapper.get('input').element.value).toBe('客户甲')
    expect(answer).toHaveBeenCalledOnce()
  } finally {
    wrapper.unmount()
    vi.useRealTimers()
  }
})

it('retires the old form and its pending status read on an account switch', async () => {
  answer.mockReset().mockRejectedValueOnce(new Error('offline'))
  getRun.mockReset().mockReturnValueOnce(new Promise(() => {}))
  const wrapper = mount(AgentClarificationForm, { props: { runId: 'r1', question } })
  await wrapper.get('input').setValue('客户甲')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  await wrapper.get('button[type=button]').trigger('click')
  productReadAccountEpoch.value++
  await flushPromises()
  expect(wrapper.find('form').exists()).toBe(false)
  expect(getRun.mock.calls[0][1].aborted).toBe(true)
  expect(answer).toHaveBeenCalledOnce()
  wrapper.unmount()
})
