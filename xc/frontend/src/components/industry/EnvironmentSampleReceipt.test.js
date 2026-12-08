import { describe, expect, it } from 'vitest'
import { validateDetail, buildReceipt, receiptMatches } from '../../../../mods/industry/environment-water-industry/frontend/views/sampleReceipt.js'

const row = {"code":"D","subject":"W1","source_ref":"TASK","receiver":"LAB","unit":"瓶","expected":"10","accepted":"0","rejected":"0","outstanding":"10","revision":1,"receipts":[]}
const form = {"code":"R","evidence":"LAB-1","received":"5","accepted":"2","seal":"1","label":"1","leak":"1","other":"0","note":"原记录核验"}
const body = buildReceipt(row, form)
const entry = { ...body, recorded_at: '2026-12-09 00:00:00', resolution: null }
const detail = { ...row, accepted: '2', rejected: '3', outstanding: '5', revision: 2, receipts: [entry] }

describe('environment water sample receipt', () => {
  it('classifies actual received samples rather than those still in transit', () => {
    expect(body).toEqual({"code":"R","evidence":"LAB-1","accepted":"2","rejected":"3","reason":"封签破损:1;标签不符:1;容器渗漏:1;其他:0;说明:原记录核验","revision":1})
    expect(buildReceipt({ ...row, unit: '份' }, { ...form, received: '2', accepted: '2', seal: '0', label: '0', leak: '0', note: '' }).rejected).toBe('0')
  })
  it.each([{"received":"0"},{"received":"6"},{"received":"11","accepted":"8"},{"seal":"0.5"},{"accepted":"-1"},{"other":"1e0"},{"evidence":" "},{"code":"/bad"},{"note":""},{"note":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}])('rejects invalid receipt %#', patch => expect(() => buildReceipt(row, { ...form, ...patch })).toThrow())
  it.each([{"unit":"千克"},{"revision":2},{"expected":"1.5"},{"outstanding":"9"},{"receiver":""},{"receipts":[{"code":"R","evidence":"LAB-1","accepted":"2","rejected":"3","reason":"封签破损:1;标签不符:1;容器渗漏:1;其他:0;说明:原记录核验","revision":1,"recorded_at":"2026-12-09 00:00:00","resolution":null}]}])('rejects invalid source %#', patch => expect(() => validateDetail({ ...row, ...patch }, 'D')).toThrow())
  it('rejects duplicate receipt or original evidence', () => {
    expect(() => buildReceipt(detail, form)).toThrow()
    expect(() => buildReceipt(detail, { ...form, code: 'R2' })).toThrow()
  })
  it('requires exact readback identity, evidence, version and totals', () => {
    expect(receiptMatches(detail, row, body)).toBe(true)
    expect(receiptMatches({ ...detail, receiver: 'OTHER' }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, receipts: [{ ...entry, reason: 'wrong' }] }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, receipts: [] }, row, body)).toBe(false)
    expect(receiptMatches({ ...detail, accepted: '3', outstanding: '4' }, row, body)).toBe(false)
  })
})
