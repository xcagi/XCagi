import { describe, expect, it } from 'vitest'
import { validateDetail, buildReceipt, receiptMatches } from '../../../../mods/industry/general-manufacturing-industry/frontend/views/qualityReceipt.js'

const row = {"code":"D","subject":"批次A","source_ref":"WO1","receiver":"工序2","unit":"件","expected":"20","accepted":"0","rejected":"0","outstanding":"20","revision":1,"receipts":[]}
const form = {"code":"R","evidence":"QC1","inspected":"12","accepted":"9","rework":"2","scrap":"1","note":"尺寸偏差"}
const body = buildReceipt(row, form)
const entry = { ...body, recorded_at: '2026-12-09 00:00:00', resolution: null }
const detail = { ...row, accepted: '9', rejected: '3', outstanding: '8', revision: 2, receipts: [entry] }

describe('manufacturing quality receipt', () => {
  it('balances inspected, first-pass and discrepancy counts', () => {
    expect(body.accepted).toBe('9')
    expect(body.rejected).toBe('3')
    expect(body.reason).toBe('实检:12;首检合格:9;返工候选:2;报废候选:1;说明:尺寸偏差')
    expect(buildReceipt({ ...row, unit: '套' }, { ...form, accepted: '12', rework: '0', scrap: '0', note: '' }).rejected).toBe('0')
  })
  it.each([{"inspected":"0"},{"inspected":"13"},{"inspected":"21","accepted":"18"},{"accepted":"9.1"},{"rework":"-1"},{"scrap":"1e0"},{"note":""},{"evidence":" "},{"code":"/bad"},{"note":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"},{"inspected":"01"},{"inspected":"10000000000"}])('rejects invalid input %#', patch => expect(() => buildReceipt(row, { ...form, ...patch })).toThrow())
  it.each([{"unit":"kg"},{"expected":"20.5"},{"outstanding":"19"},{"revision":2},{"subject":""},{"code":"X"}])('rejects invalid source %#', patch => expect(() => validateDetail({ ...row, ...patch }, 'D')).toThrow())
  it('rejects duplicate proof and verifies persisted identity and payload', () => {
    expect(() => buildReceipt(detail, form)).toThrow()
    expect(receiptMatches(detail, row, body)).toBe(true)
    expect(receiptMatches({ ...detail, receiver: '其他' }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, receipts: [{ ...entry, reason: 'different' }] }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, receipts: [] }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, outstanding: '9' }, row, body)).toBe(false)
  })
})
