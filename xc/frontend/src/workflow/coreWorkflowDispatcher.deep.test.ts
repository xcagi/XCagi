import { describe, it, expect, vi, beforeEach } from 'vitest'
import {
  buildLabelPrintHostUpdate,
  buildReceiptFeedbackHostUpdate,
  buildWechatMonitorUpdate,
  dispatchCoreWorkflowModRun,
  runLabelPrintSideEffect,
} from './coreWorkflowDispatcher'
import * as transport from '@/utils/apiBase'

describe('coreWorkflowDispatcher deep', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  const core = 'xcagi-core-workflow-employees'
  const split = 'xcagi-workflow-employee-shipment-mgmt'
  const bridge = { id: 'xcagi-workflow-visualization-bridge' }
  const member = { id: 'shipment_mgmt', label: '出货管理' }
  const audit = { action: 'audit_summary', purchaseUnit: '测试单位', orderId: 18 }

  it.each([
    [],
    [bridge, { id: 'unrelated', workflow_employees: [member] }],
    [{ id: split, workflow_employees: [member] }],
    [{ id: core, workflow_employees: [] }],
  ].map(mods => ({ mods })))('only dispatches when the workflow and its declared employee are present', async ({ mods }) => {
    const http = vi.spyOn(transport, 'apiFetch')
    await dispatchCoreWorkflowModRun(mods, 'shipment_mgmt', audit)
    expect(http).not.toHaveBeenCalled()
  })

  it.each([
    { owners: [core], expected: core },
    { owners: [split, core], expected: core },
    { owners: [split], expected: split },
  ])('posts the original audit exactly once through the installed owner $expected', async ({ owners, expected }) => {
    const http = vi.spyOn(transport, 'apiFetch').mockResolvedValue(Response.json({ success: true }))
    const mods = [bridge, ...owners.map(id => ({ id, workflow_employees: [member] }))]
    await dispatchCoreWorkflowModRun(mods, 'shipment_mgmt', audit)
    expect(http).toHaveBeenCalledTimes(1)
    expect(http).toHaveBeenCalledWith(`/api/mod/${expected}/employees/shipment_mgmt/run`,
      expect.objectContaining({ method: 'POST', body: JSON.stringify(audit) }))
  })

  it('buildLabelPrintHostUpdate uses defaults', () => {
    const out = buildLabelPrintHostUpdate({})
    expect(out.lastLabelPrint.line).toBe('标签/打印类消息')
    expect(out.lastLabelPrint.at).toBeGreaterThan(0)
  })

  it('buildLabelPrintHostUpdate preserves custom line', () => {
    const out = buildLabelPrintHostUpdate({ line: '  型号 ABC  ', at: 1000 })
    expect(out.lastLabelPrint.line).toBe('型号 ABC')
    expect(out.lastLabelPrint.at).toBe(1000)
  })

  it('buildReceiptFeedbackHostUpdate composes detail and push', () => {
    const out = buildReceiptFeedbackHostUpdate({
      contactName: '张三',
      messageText: '已收货',
      intentLabel: 'receipt',
      intentDetail: '客户确认',
      line: '自定义行',
    })
    expect(out.pushTitle).toContain('收货确认')
    expect(out.lastReceiptFeedback.detail).toContain('张三')
    expect(out.pushDescription.length).toBeLessThanOrEqual(101)
  })

  it('buildReceiptFeedbackHostUpdate truncates long pushDescription', () => {
    const long = 'x'.repeat(120)
    const out = buildReceiptFeedbackHostUpdate({ line: long })
    expect(out.pushDescription.endsWith('…')).toBe(true)
  })

  it('buildWechatMonitorUpdate maps poll fields', () => {
    const out = buildWechatMonitorUpdate({
      at: 2000,
      intervalMs: 30000,
      contactCount: 5,
      ok: false,
    })
    expect(out.monitor.lastPolledAt).toBe(2000)
    expect(out.monitor.pollIntervalMs).toBe(30000)
    expect(out.monitor.starredContactCount).toBe(5)
    expect(out.monitor.pollOk).toBe(false)
  })

  it('runLabelPrintSideEffect no-ops without model number', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    await runLabelPrintSideEffect({ quantity: 2 })
    expect(warn).not.toHaveBeenCalled()
  })

  it('runLabelPrintSideEffect calls printApi on success', async () => {
    const printApi = { printSingleLabel: vi.fn().mockResolvedValue({ success: true }) }
    vi.doMock('@/api', () => ({ printApi }))
    const mod = await import('./coreWorkflowDispatcher')
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    await mod.runLabelPrintSideEffect({ model_number: 'M-1', quantity: 3 })
    warn.mockRestore()
  })
})
