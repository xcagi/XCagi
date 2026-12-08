import { describe, expect, it } from 'vitest'
import { buildReceipt, receiptMatches } from '../../../../mods/industry/energy-power-industry/frontend/views/arrivalAcceptance.js'

const row = {"unit":"台","revision":2,"outstanding":"10"}
const form = {"code":"R-1","evidence":" A-1 ","arrived":"8","qualified":"4","damaged":"2","accessories":"1","documents":"1","note":"外观及配件待处理"}
describe('energy equipment arrival acceptance', () => {
  it('classifies only arrived devices and preserves the exact evidence', () => {
    expect(buildReceipt(row, form)).toEqual({"code":"R-1","evidence":"A-1","accepted":"4","rejected":"4","reason":"外观损伤:2;附件不齐:1;资料不齐:1;说明:外观及配件待处理","revision":2})
    expect(buildReceipt({ ...row, unit: '套' }, form).accepted).toBe('4')
    expect(buildReceipt(row, { ...form, arrived: '1', qualified: '1', damaged: '0', accessories: '0', documents: '0', note: '' }).reason).toBe('')
  })
  it('handles the maximum integral quantity without rounding', () => {
    expect(buildReceipt({ ...row, outstanding: '9999999999' }, { ...form, arrived: '9999999999', qualified: '9999999999', damaged: '0', accessories: '0', documents: '0' }).accepted).toBe('9999999999')
  })
  it.each(["0","-1","1.5","01","1e1","10000000000",""])('rejects invalid arrived count %s', arrived => {
    expect(() => buildReceipt(row, { ...form, arrived })).toThrow()
  })
  it.each([{"qualified":"3"},{"damaged":"-1"},{"evidence":" "},{"code":"bad/id"},{"note":" "},{"note":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"},{"arrived":"11","qualified":"7"}])('rejects invalid acceptance %j', patch => {
    expect(() => buildReceipt(row, { ...form, ...patch })).toThrow()
  })
  it.each([{"unit":"kg"},{"revision":0},{"revision":"2"},{"outstanding":"7"},{"outstanding":"10.5"}])('rejects invalid original order %j', patch => {
    expect(() => buildReceipt({ ...row, ...patch }, form)).toThrow()
  })
  it('does not claim success without exact receipt readback', () => {
    const body = buildReceipt(row, form)
    expect(receiptMatches({ ...body, recorded_at: 'now' }, body)).toBe(true)
    for (const key of ['code', 'evidence', 'accepted', 'rejected', 'reason']) expect(receiptMatches({ ...body, [key]: 'other' }, body)).toBe(false)
    expect(receiptMatches(null, body)).toBe(false)
  })
})
