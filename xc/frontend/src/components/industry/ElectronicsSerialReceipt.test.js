import { describe, it, expect } from 'vitest'
import { buildReceipt, parseSerial, serialHistory, receiptMatches } from '../../../../mods/industry/electronics-appliance-industry/frontend/views/serialReceipt.js'
const row = { code:'D1', subject:'板卡', source_ref:'WO1', receiver:'T1', unit:'块', expected:'3', accepted:'0', rejected:'0', outstanding:'3', revision:1, receipts:[] }
const form = { code:'R1', evidence:'TEST1', serial:'ABC-1', outcome:'P', note:'' }
const body = buildReceipt(row, form)
const done = { ...row, accepted:'1', outstanding:'2', revision:2, receipts:[{...body, recorded_at:'2026-01-01'}] }
describe('electronics per-unit test receipt', () => {
  it('writes precisely one passed unit and reads back exact original evidence', () => {
    expect(body).toEqual({ code:'R1', evidence:'TEST1', accepted:'1', rejected:'0', reason:'SN1|ABC-1|P|', revision:1 })
    expect(receiptMatches(done,row,body)).toBe(true)
    expect(serialHistory(done).records[0].serial).toBe('ABC-1')
  })
  it('requires a failure reason and maps a failed test to discrepancy', () => {
    expect(() => buildReceipt(row,{...form,outcome:'F'})).toThrow()
    expect(buildReceipt(row,{...form,outcome:'F',note:'开机失败'}).rejected).toBe('1')
  })
  it.each(['', 'A|B', 'A B', 'A\nB', 'A'.repeat(65)])('rejects invalid serial %j', serial => {
    expect(() => buildReceipt(row,{...form,serial})).toThrow()
  })
  it('rejects duplicate serial, duplicate proof and stale/mismatched readback', () => {
    expect(() => buildReceipt(done,{...form,code:'R2',evidence:'TEST2'})).toThrow()
    expect(() => buildReceipt(done,{...form,code:'R2',serial:'ABC-2'})).toThrow()
    expect(receiptMatches({...done, receipts:[{...done.receipts[0],evidence:'OTHER'}]},row,body)).toBe(false)
    expect(receiptMatches(row,row,body)).toBe(false)
  })
  it('shows historical quantity receipts separately and rejects malformed tagged records', () => {
    expect(serialHistory({...done,receipts:[{...done.receipts[0],reason:'old'}]}).legacy).toBe(1)
    expect(() => parseSerial('SN1|X|F|')).toThrow()
    expect(() => serialHistory({...done,receipts:[{...done.receipts[0],reason:'SN1|X|F|broken'}]})).toThrow()
  })
})
