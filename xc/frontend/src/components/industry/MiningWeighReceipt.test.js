import { describe, expect, it } from 'vitest'
import { validateDetail, buildReceipt, receiptMatches } from '../../../../mods/industry/mining-resources-industry/frontend/views/weighReceipt.js'

const row = {"code":"D","subject":"矿料A","source_ref":"T1","receiver":"S1","unit":"吨","expected":"20","accepted":"0","rejected":"0","outstanding":"20","revision":1,"receipts":[]}
const form = {"code":"R","evidence":"W1","gross":"35.123","tare":"20.001","accepted":"15.1","rejected":"0.022","note":"杂质"}
const body = buildReceipt(row, form)
const entry = { ...body, recorded_at: '2026-12-09 00:00:00', resolution: null }
const detail = { ...row, accepted: '15.1', rejected: '0.022', outstanding: '4.878', revision: 2, receipts: [entry] }

describe('mining weigh receipt', () => {
  it('calculates exact net tonnes and persists the original weights', () => {
    expect(body.accepted).toBe('15.1')
    expect(body.rejected).toBe('0.022')
    expect(body.reason).toBe('复磅毛重:35.123吨;皮重:20.001吨;净重:15.122吨;说明:杂质')
    expect(buildReceipt(row, { ...form, gross: '20.1', tare: '20', accepted: '0.100', rejected: '0', note: '' }).accepted).toBe('0.1')
  })
  it.each([{"gross":"20.001"},{"gross":"20"},{"gross":"35.1231"},{"tare":"-1"},{"accepted":"15.101"},{"gross":"45.123","accepted":"25.1"},{"note":""},{"evidence":" "},{"code":"/bad"},{"gross":"1e2"},{"note":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}])('rejects invalid input %#', patch => expect(() => buildReceipt(row, { ...form, ...patch })).toThrow())
  it.each([ { unit: '千克' }, { revision: 2 }, { outstanding: '19' }, { subject: '' }, { expected: '20.0001' } ])('rejects invalid source %#', patch => expect(() => validateDetail({ ...row, ...patch }, 'D')).toThrow())
  it('rejects repeated receipts and requires exact authoritative readback', () => {
    expect(() => buildReceipt(detail, form)).toThrow()
    expect(receiptMatches(detail, row, body)).toBe(true)
    expect(receiptMatches({ ...detail, receiver: 'S2' }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, receipts: [{ ...entry, reason: 'bad' }] }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, receipts: [] }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, outstanding: '4.879' }, row, body)).toBe(false)
  })
})
