import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AgentClarificationForm from './AgentClarificationForm.vue'
const answer = vi.hoisted(() => vi.fn())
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
