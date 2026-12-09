import { describe, expect, it } from 'vitest'
import { buildReceipt, classifyReceipt, parseMarker } from '../../../../mods/industry/new-energy-equipment-industry/frontend/views/equipmentDispatch.js'
const row = {"code":"D1","subject":"X-200/B01","unit":"台","revision":1,"expected":"3","accepted":"0","rejected":"0","outstanding":"3","receipts":[]}
const form = {"code":"R1","evidence":" E-1 ","serial":"SN-01","actual":"X-200/B01","packing":"Y","documents":"Y","report":"Y","note":""}
describe('new energy equipment dispatch', () => {
  it('registers one matched unit and keeps original evidence', () => {
    const body = buildReceipt(row, form)
    expect(body).toMatchObject({ accepted: '1', rejected: '0', evidence: 'E-1', revision: 1 })
    expect(parseMarker(body.reason)).toEqual(['SN-01','X-200/B01','Y','Y','Y',''])
  })
  it.each([{"actual":"X-201/B01"},{"packing":"N"},{"documents":"N"},{"report":"N"}])('records difference %j', patch => {
    expect(() => buildReceipt(row, { ...form, ...patch })).toThrow()
    expect(buildReceipt(row, { ...form, ...patch, note:'待核对' })).toMatchObject({accepted:'0',rejected:'1'})
  })
  it.each([{"serial":"bad/id"},{"packing":""},{"code":"bad/id"},{"evidence":" "},{"actual":" "},{"report":true},{"note":"a\nb"},{"note":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"},{"actual":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx","serial":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx","note":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}])('rejects invalid fields %j', patch => {
    expect(() => buildReceipt(row, { ...form, ...patch })).toThrow()
  })
  it.each([{"unit":"kg"},{"revision":0},{"outstanding":"0"},{"outstanding":"2.5"},{"outstanding":"2"},{"receipts":null}])('rejects invalid source %j', patch => {
    expect(() => buildReceipt({ ...row, ...patch }, form)).toThrow()
  })
  it('distinguishes absent, exact and conflicting readback', () => {
    const body = buildReceipt(row, form)
    expect(classifyReceipt(row, body)).toBe('absent')
    expect(classifyReceipt({ ...row, receipts:[body] }, body)).toBe('matched')
    for (const key of ['code','evidence','accepted','rejected','reason']) {
      expect(classifyReceipt({ ...row, receipts:[{ ...body, [key]:'other' }] }, body)).toBe('conflict')
    }
    expect(() => buildReceipt({ ...row, receipts:[body] }, { ...form, code:'R2', evidence:'E-2' })).toThrow()
    expect(() => buildReceipt({ ...row, receipts:[{reason:'NE1|bad'}] }, form)).toThrow()
    expect(buildReceipt({ ...row, receipts:[{reason:'旧通用回执',code:'R0',evidence:'E0'}] }, form).accepted).toBe('1')
  })
})
