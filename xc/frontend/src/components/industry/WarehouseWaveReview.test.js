import { describe, expect, it } from 'vitest'
import { loadWaveReview } from '../../../../mods/industry/warehousing-distribution-industry/frontend/views/waveReview.js'

const row = (code, overrides = {}) => ({ code, source_ref: 'ERP-1', receiver: '甲', subject: '波次-SKU',
  unit: '件', expected: '10.015', accepted: '4.015', rejected: '1', outstanding: '5', revision: 2,
  unresolved_receipts: 1, ...overrides })
const page = (records, next_after = null) => ({ records, next_after })
const signal = () => new AbortController().signal

describe('warehouse wave pending reconciliation', () => {
  it('combines exact quantities across pages but not goods, teams or units; retains closed discrepancies', async () => {
    const report = await loadWaveReview(async after => !after ? page([row('A')], 'A') : page([
      row('B', { expected: '0.125', accepted: '0', rejected: '0', outstanding: '0.125', revision: 1, unresolved_receipts: 0 }),
      row('C', { unit: '箱' }), row('D', { receiver: '乙', expected: '5.015', outstanding: '0' }),
      row('E', { expected: '4.015', rejected: '0', outstanding: '0', unresolved_receipts: 0 }),
      row('F', { subject: '其他货物' }),
    ]), signal())
    expect(report.groups.map(g => [g.receiver, g.subject, g.unit, g.outstanding, g.pending, g.discrepancies])).toEqual([
      ['甲', '波次-SKU', '件', '5.125', 2, 1], ['甲', '波次-SKU', '箱', '5', 1, 1],
      ['乙', '波次-SKU', '件', '0', 0, 1], ['甲', '其他货物', '件', '5', 1, 1],
    ])
    expect(report.rows.map(r => r.code)).toEqual(['A', 'B', 'C', 'D', 'F'])
  })
  it('returns empty only after a complete empty response', async () => {
    expect(await loadWaveReview(async () => page([]), signal())).toEqual({ rows: [], groups: [] })
  })
  it.each([
    [page([row('A')], 'Z')], [page([row('B'), row('A')])],
    [page([row('A', { outstanding: '6' })])], [page([row('A', { expected: '1e1' })])],
    [page([row('A', { unresolved_receipts: 2 })])],
  ])('rejects invalid page %#', async bad => {
    await expect(loadWaveReview(async () => bad, signal())).rejects.toThrow()
  })
  it('rejects duplicate rows, read failures and truncated scans', async () => {
    await expect(loadWaveReview(async () => page([row('A')], 'A'), signal())).rejects.toThrow()
    await expect(loadWaveReview(async after => {
      if (after) throw new Error('403')
      return page([row('A')], 'A')
    }, signal())).rejects.toThrow('403')
    await expect(loadWaveReview(async () => page([row('A')], 'A'), signal(), 1)).rejects.toThrow()
  })
  it('rejects an obsolete account read even if transport resolves after abort', async () => {
    const controller = new AbortController()
    await expect(loadWaveReview(async () => {
      controller.abort()
      return page([row('A')])
    }, controller.signal)).rejects.toThrow()
  })
})
