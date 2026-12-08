import { describe, expect, it } from 'vitest'
import { gradeReceipt, receiptMatches } from '../../../../mods/industry/agricultural-products-distribution-industry/frontend/views/grading.js'

const row = { unit: '千克', outstanding: '10.015' }
const form = { net: '10.015', normal: '7', downgraded: '3', rejected: '0.015' }
describe('produce distribution grading', () => {
  it('balances grades and loss exactly', () => {
    expect(gradeReceipt(row, form)).toEqual({ accepted: '10', rejected: '0.015' })
    expect(gradeReceipt(row, { net: '1', normal: '0', downgraded: '0', rejected: '1' })).toEqual({ accepted: '0', rejected: '1' })
    expect(gradeReceipt(row, { net: '1', normal: '0', downgraded: '1', rejected: '0' })).toEqual({ accepted: '1', rejected: '0' })
  })
  it('handles the API maximum precisely', () => {
    expect(gradeReceipt({ unit: '千克', outstanding: '9999999999.999' }, { net: '9999999999.999', normal: '9999999999.998', downgraded: '0.001', rejected: '0' }).accepted).toBe('9999999999.999')
  })
  it.each(['6', '-7', '7.0001', '7e0', '07', '', '10000000000'])('rejects invalid or unbalanced grade %s', normal => {
    expect(() => gradeReceipt(row, { ...form, normal })).toThrow()
  })
  it('rejects zero weight, boxes, missing record and excess', () => {
    expect(() => gradeReceipt(row, { net: '0', normal: '0', downgraded: '0', rejected: '0' })).toThrow()
    expect(() => gradeReceipt({ ...row, unit: '箱' }, form)).toThrow()
    expect(() => gradeReceipt(null, form)).toThrow()
    expect(() => gradeReceipt({ ...row, outstanding: '10' }, form)).toThrow()
  })
  it('requires exact receipt readback', () => {
    const body = { code: 'R1', evidence: 'G1', accepted: '10', rejected: '0.015', reason: '损耗' }
    expect(receiptMatches({ ...body, recorded_at: 'now' }, body)).toBe(true)
    for (const key of Object.keys(body)) expect(receiptMatches({ ...body, [key]: 'other' }, body)).toBe(false)
    expect(receiptMatches(null, body)).toBe(false)
  })
})
