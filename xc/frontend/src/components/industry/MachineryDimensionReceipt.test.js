import { describe, expect, it } from 'vitest'
import { validateDetail, buildReceipt, receiptMatches, dimension } from '../../../../mods/industry/machinery-equipment-industry/frontend/views/dimensionReceipt.js'

const row = {"code":"D","subject":"P1","source_ref":"WO1","receiver":"QC","unit":"件","expected":"10","accepted":"0","rejected":"0","outstanding":"10","revision":1,"receipts":[]}
const form = {"code":"R","evidence":"QC-1","drawing":"DWG-A/r2","characteristic":"孔径","lower":"9.995","upper":"10.005","measured":"9.995,10.005,10.006","note":"超差隔离"}
const body = buildReceipt(row, form)
const entry = { ...body, recorded_at: '2026-12-09 00:00:00', resolution: null }
const detail = { ...row, accepted: '2', rejected: '1', outstanding: '7', revision: 2, receipts: [entry] }

describe('machinery dimension receipt', () => {
  it('uses exact inclusive bounds and keeps each measurement', () => {
    expect(body).toEqual({"code":"R","evidence":"QC-1","accepted":"2","rejected":"1","reason":"单特性(mm);图纸=DWG-A/r2;特性=孔径;下限=9.995;上限=10.005;实测=9.995,10.005,10.006;说明=超差隔离","revision":1})
    expect(dimension('-0.001')).toBe(-1)
    expect(dimension('999999.999')).toBe(999999999)
    expect(buildReceipt({ ...row, unit: '套' }, { ...form, lower: '-0.001', upper: '0.001', measured: '-0.001,0,0.001', note: '' }).accepted).toBe('3')
  })
  it.each([{"lower":"10.006"},{"measured":"1e1"},{"measured":"10.0001"},{"measured":"10,"},{"measured":"1,2,3,4,5,6"},{"measured":""},{"drawing":""},{"characteristic":"a;b"},{"note":""},{"evidence":" "},{"code":"/bad"}])('rejects invalid inspection %#', patch => {
    expect(() => buildReceipt(row, { ...form, ...patch })).toThrow()
  })
  it('rejects quantity overflow, malformed history and duplicate evidence', () => {
    expect(() => buildReceipt({ ...row, expected: '2', outstanding: '2' }, form)).toThrow()
    expect(() => validateDetail({ ...row, unit: '千克' }, 'D')).toThrow()
    expect(() => validateDetail({ ...row, expected: '1.5' }, 'D')).toThrow()
    expect(() => validateDetail({ ...row, revision: 2 }, 'D')).toThrow()
    expect(() => buildReceipt(detail, form)).toThrow()
    expect(() => buildReceipt(detail, { ...form, code: 'R2' })).toThrow()
  })
  it('requires exact persisted receipt and document identity', () => {
    expect(receiptMatches(detail, row, body)).toBe(true)
    expect(receiptMatches({ ...detail, source_ref: 'OTHER' }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, receipts: [{ ...entry, reason: 'other' }] }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, accepted: '3', outstanding: '6' }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, receipts: [] }, row, body)).toBe(false)
  })
})
