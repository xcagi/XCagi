import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AgentClarificationForm from './AgentClarificationForm.vue'
const answer = vi.hoisted(() => vi.fn())
const upload = vi.hoisted(() => vi.fn())
vi.mock('@/utils/chatArtifactContext', () => ({ uploadChatArtifactsDetailed: upload }))
vi.mock('@/api/agentRuns', () => ({ agentRunsApi: { answerClarification: answer } }))
const question = { step_id: 's1', question: '请提供客户', fields: [{ key: 'unit_name', label: '客户单位', type: 'string' }] }
describe('clarification form', () => {
  beforeEach(() => { answer.mockReset() })
  it('submits a numeric answer for only the missing quotation line field', async () => {
    answer.mockResolvedValue({ success: true })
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
    answer.mockResolvedValue({ success: true })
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
    answer.mockRejectedValue(new Error('稍后重试'))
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
  answer.mockReset().mockResolvedValue({ success: true })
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
  answer.mockReset().mockResolvedValue({ success: true })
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
  answer.mockReset().mockResolvedValue({ success: true })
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
