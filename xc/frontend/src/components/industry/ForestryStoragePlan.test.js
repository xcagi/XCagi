import { describe, expect, it } from 'vitest'
import { summarizePlan, collectPlan, resolutionBody, resolutionMatches } from '../../../../mods/industry/forestry-livestock-fisheries-industry/frontend/views/storagePlan.js'

const row = {"code":"A","source_ref":"PLAN","unit":"千克","expected":"10.015","accepted":"8","rejected":"1","outstanding":"1.015","revision":2,"unresolved_receipts":1,"status":"partial"}
const receipt = {"code":"R","evidence":"WEIGH","accepted":"8","rejected":"1","reason":"损耗","recorded_at":"2026-12-08 09:10:00","resolution":null}
const form = {"outcome":"variance_agreed","evidence":"SIGNED","note":"已确认差异"}
describe('forestry storage plan reconciliation', () => {
  it('keeps units, pending quantity and unresolved discrepancies separate', () => {
    const totals = summarizePlan([row, { ...row, code: 'B', unit: '箱' }], 'PLAN')
    expect(totals).toHaveLength(2)
    expect(totals[0]).toMatchObject({ unit: '千克', outstanding: '1.015', pendingBatches: 1, unresolved: 1 })
    expect(summarizePlan([], 'PLAN')).toEqual([])
  })
  it.each([
    [row, row], [{ ...row, source_ref: 'OTHER' }], [{ ...row, outstanding: '0' }],
    [{ ...row, status: 'accepted' }], [{ ...row, unit: '吨' }], [{ ...row, unresolved_receipts: 2 }],
    [{ ...row, expected: '1e3' }]
  ].map(rows => [rows]))('rejects inconsistent records %#', rows => {
    expect(() => summarizePlan(rows, 'PLAN')).toThrow()
  })
  it('keeps large aggregate exact', () => {
    const max = { ...row, expected: '9999999999.999', accepted: '0', rejected: '0', outstanding: '9999999999.999', revision: 1, unresolved_receipts: 0, status: 'open' }
    expect(summarizePlan(Array.from({ length: 200 }, (_, i) => ({ ...max, code: 'R' + i })), 'PLAN')[0].expected).toBe('1999999999999.8')
  })
  it('accepts exact cursor and rejects duplicate, malformed and truncated pagination', async () => {
    const first = Array.from({ length: 50 }, (_, i) => ({ ...row, code: String(i).padStart(3, '0') }))
    expect((await collectPlan('PLAN', async after => after ? { records: [{ ...row, code: '050' }], next_after: null } : { records: first, next_after: '049' })).rows).toHaveLength(51)
    expect((await collectPlan('PLAN', async () => ({ records: [], next_after: null }))).rows).toEqual([])
    await expect(collectPlan('PLAN', async after => after ? { records: [], next_after: null } : { records: first, next_after: '049' })).rejects.toThrow('续页')
    await expect(collectPlan('PLAN', async () => ({ records: [row, row], next_after: null }))).rejects.toThrow()
    await expect(collectPlan('PLAN', async () => ({ records: [row], next_after: 'A' }))).rejects.toThrow()
    let i = 0
    await expect(collectPlan('PLAN', async () => {
      const records = Array.from({ length: 50 }, () => ({ ...row, code: String(++i).padStart(4, '0') }))
      return { records, next_after: records.at(-1).code }
    })).rejects.toThrow()
  })
  it('requires unresolved discrepancy, independent evidence and exact readback', () => {
    const body = resolutionBody(receipt, form)
    expect(body.evidence).toBe('SIGNED')
    expect(() => resolutionBody(receipt, { ...form, evidence: 'WEIGH' })).toThrow()
    expect(() => resolutionBody({ ...receipt, rejected: '0' }, form)).toThrow()
    expect(() => resolutionBody({ ...receipt, resolution: {} }, form)).toThrow()
    expect(() => resolutionBody(receipt, { ...form, outcome: 'invalid' })).toThrow()
    const record = { ...receipt, resolution: { ...body, receipt: 'R', recorded_at: 'now' } }
    const detail = { ...row, receipts: [record] }
    expect(resolutionMatches(detail, row, receipt, body)).toBe(true)
    expect(resolutionMatches({ ...detail, receipts: [{ ...record, recorded_at: 'changed' }] }, row, receipt, body)).toBe(false)
    expect(resolutionMatches({ ...detail, source_ref: 'OTHER' }, row, receipt, body)).toBe(false)
    expect(resolutionMatches({ ...detail, receipts: [record, record] }, row, receipt, body)).toBe(false)
    expect(resolutionMatches({ ...detail, receipts: [{ ...record, resolution: { ...record.resolution, receipt: 'WRONG' } }] }, row, receipt, body)).toBe(false)
  })
})
