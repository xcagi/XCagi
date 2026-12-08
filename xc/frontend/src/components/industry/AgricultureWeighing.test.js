import { describe, expect, it } from 'vitest'
import { calculateWeighing, receiptMatches } from '../../../../mods/industry/agriculture-planting-industry/frontend/views/weighing.js'

const row = { unit: '千克', outstanding: '10.015' }
describe('agriculture harvest weighing', () => {
  it('subtracts tare and separates accepted/rejected without floating point drift', () => {
    expect(calculateWeighing(row, '12.015', '2', '0.015')).toEqual({ net: '10.015', accepted: '10', rejected: '0.015' })
    expect(calculateWeighing(row, '1.001', '1', '0.001')).toEqual({ net: '0.001', accepted: '0', rejected: '0.001' })
  })
  it('handles the existing API maximum exactly', () => {
    expect(calculateWeighing({ unit: '千克', outstanding: '9999999999.999' }, '9999999999.999', '0', '0').accepted).toBe('9999999999.999')
  })
  it.each([['1','1','0'], ['1','2','0'], ['2','0','3'], ['12','0','0'], ['1e3','0','0'], ['1.0001','0','0'], ['-1','0','0'], ['01','0','0'], ['10000000000','0','0'], ['1','0','']])('rejects invalid weight %s/%s/%s', (gross, tare, rejected) => {
    expect(() => calculateWeighing(row, gross, tare, rejected)).toThrow()
  })
  it('never converts boxes to kilograms', () => {
    expect(() => calculateWeighing({ ...row, unit: '箱' }, '1', '0', '0')).toThrow()
  })
  it('verifies original receipt evidence and exact quantities before success', () => {
    const body = { code: 'R1', evidence: 'W1', accepted: '1', rejected: '0', reason: '' }
    expect(receiptMatches({ ...body, recorded_at: 'now' }, body)).toBe(true)
    expect(receiptMatches({ ...body, evidence: 'W2' }, body)).toBe(false)
    expect(receiptMatches(null, body)).toBe(false)
    expect(receiptMatches({ ...body, accepted: '2' }, body)).toBe(false)
  })
})
