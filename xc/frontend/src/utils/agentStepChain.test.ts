import { describe, expect, it } from 'vitest'
import { actionDisplayName, executionActorLabel, executionActivityLabel, executionProgressDisplayText, executionToolTitle, toolDisplayName, toolIconClass } from './toolLabels'
import {
  chainDurationMs,
  chainState,
  hasStepDetails,
  isDocumentTemplateChange,
  stepsFromNodeResults,
  stepStateIcon,
} from './agentStepChain'

describe('stepsFromNodeResults', () => {
  it('preserves trace/error fields and distinguishes zero from missing or invalid time', () => {
    const rows = [0, undefined, -1, NaN, Infinity].map((duration_ms, index) => ({
      node_id: `n${index}`, success: false, tool_id: 'excel', action: 'read', duration_ms,
      trace_id: 'trace-a', span_id: 'span-a', parent_span_id: 'span-parent', run_id: 'run-a',
      task_id: 'task-a', request_id: 'request-a', call_id: 'call-a', attempt: 2,
      error_code: 'tool_timeout', error_type: 'TimeoutError',
    }))
    const steps = stepsFromNodeResults(rows)
    expect(steps[0]).toMatchObject({ durationMs: 0, trace_id: 'trace-a', span_id: 'span-a', run_id: 'run-a',
      error_code: 'tool_timeout', error_type: 'TimeoutError', attempt: 2 })
    expect(steps.slice(1).every(step => step.durationMs === undefined)).toBe(true)
    expect(chainDurationMs(steps)).toBeUndefined()
    expect(chainDurationMs([steps[0]])).toBe(0)
  })

  it('把成功的 node_results 映射为已完成步骤', () => {
    const steps = stepsFromNodeResults([
      { node_id: 'n1', success: true, tool_id: 'business_db', action: 'query', output_preview: '3 行', duration_ms: 320 },
    ])
    expect(steps).toHaveLength(1)
    expect(steps[0]).toMatchObject({
      id: 'n1',
      title: '业务数据库',
      subtitle: '查询',
      state: 'success',
      durationMs: 320,
      output: '3 行',
    })
    expect(hasStepDetails(steps[0])).toBe(true)
  })

  it('失败步骤保留错误与建议', () => {
    const steps = stepsFromNodeResults([
      {
        node_id: 'n2',
        success: false,
        tool_id: 'excel',
        action: 'write',
        error: '文件被占用',
        recovery_hint: '关闭 Excel 后重试',
        retries: 2,
      },
    ])
    expect(steps[0].state).toBe('failed')
    expect(steps[0].error).toBe('文件被占用')
    expect(steps[0].hint).toBe('关闭 Excel 后重试')
    expect(steps[0].retries).toBe(2)
  })

  it('空输入返回空数组', () => {
    expect(stepsFromNodeResults(undefined)).toEqual([])
    expect(stepsFromNodeResults([])).toEqual([])
  })
})

describe('chainState / chainDurationMs', () => {
  it('失败优先于其他状态', () => {
    const steps = stepsFromNodeResults([
      { node_id: 'a', success: true, tool_id: 'x', action: 'y' },
      { node_id: 'b', success: false, tool_id: 'x', action: 'y' },
    ])
    expect(chainState(steps)).toBe('failed')
  })

  it('全部成功时为 success', () => {
    const steps = stepsFromNodeResults([{ node_id: 'a', success: true, tool_id: 'x', action: 'y' }])
    expect(chainState(steps)).toBe('success')
  })

  it('累加各步骤耗时', () => {
    const steps = stepsFromNodeResults([
      { node_id: 'a', success: true, tool_id: 'x', action: 'y', duration_ms: 100 },
      { node_id: 'b', success: true, tool_id: 'x', action: 'y', duration_ms: 250 },
    ])
    expect(chainDurationMs(steps)).toBe(350)
  })

  it('无耗时返回 undefined', () => {
    expect(chainDurationMs([])).toBeUndefined()
  })
})

describe('isDocumentTemplateChange', () => {
  it('模板库工具完成时需要通知页面刷新', () => {
    expect(
      isDocumentTemplateChange({ phase: 'finished', tool_id: 'document_template', action: 'clear' }),
    ).toBe(true)
  })

  it('执行中或其它工具不触发刷新', () => {
    expect(isDocumentTemplateChange({ phase: 'started', tool_id: 'document_template' })).toBe(false)
    expect(isDocumentTemplateChange({ phase: 'finished', tool_id: 'elt_import' })).toBe(false)
    expect(isDocumentTemplateChange(undefined)).toBe(false)
  })
})

describe('执行链中文展示', () => {
  it.each(['execute_action', 'execute action', 'Execute Action', 'mcp__xiaox__execute_action'])('localizes %s without changing its tool identity', (raw) => {
    expect(toolDisplayName(raw)).toBe('执行任务')
    expect(toolIconClass(raw)).toBe('fa-wrench')
    expect(actionDisplayName(raw)).toBe('执行任务')
    expect(executionActivityLabel(raw)).toBe('小C正在执行…')
    expect(executionToolTitle(raw, '', 'running', '工具')).toBe('小C正在执行…')
    expect(executionToolTitle(raw, '', 'unknown', '工具')).toBe('小C等待结果核对')
    expect(executionProgressDisplayText(raw)).toBe('执行任务')
    const [step] = stepsFromNodeResults([{ node_id: 'n', tool_id: raw, action: raw, success: false, error: 'TimeoutError' }])
    expect(step).toMatchObject({ toolId: raw, action: raw, title: '执行任务', state: 'failed', error: 'TimeoutError' })
  })
  it('keeps useful Chinese progress, avoids raw unknown identifiers, and does not invent completion', () => {
    expect(executionActivityLabel('正在读取附件')).toBe('小C正在读取附件')
    expect(executionActivityLabel('unexpected_status')).toBe('小C正在执行…')
    expect(executionProgressDisplayText('unexpected_status')).toBe('执行记录')
    expect(executionProgressDisplayText('A 已处理 100 行')).toBe('A 已处理 100 行')
    expect(toolDisplayName('custom_tool')).toBe('工具')
    expect(executionToolTitle('execute_action', '', 'success', '工具')).toBe('执行任务')
  })
})

it('retains the existing tool state glyphs and actual terminal icon', () => {
  expect(toolIconClass('execute_read')).toBe('fa-database')
  expect(toolIconClass('mcp__xiaox__execute_read')).toBe('fa-database')
  expect(toolIconClass('shell', 'execute')).toBe('fa-terminal')
  expect(toolIconClass('excel', 'read')).toBe('fa-table')
  expect(toolIconClass('browser', 'search')).toBe('fa-globe')
  expect(stepStateIcon('running')).toBe('fa-circle-o-notch fa-spin')
  expect(stepStateIcon('success')).toBe('fa-check-circle')
  expect(stepStateIcon('failed')).toBe('fa-times-circle')
  expect(stepStateIcon('waiting')).toBe('fa-pause-circle')
  expect(stepStateIcon('unknown')).toBe('fa-question-circle')
})

it('uses deployment identity without rewriting business content', () => {
  expect(executionActorLabel('小C正在执行…', true)).toBe('小X正在执行…')
  expect(executionActorLabel('小X等待结果核对', false)).toBe('小C等待结果核对')
  expect(executionActorLabel('小C的客户资料', true)).toBe('小C的客户资料')
})
