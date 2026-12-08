import { expect, it } from 'vitest'
import { filterTransfers, mergeTransferPage } from '../../../../mods/industry/chain-retail-industry/frontend/views/transferReview.js'

const a = { code: 'A', receiver: '东店', outstanding: '0', unresolved_receipts: 1 }
const b = { code: 'B', receiver: '西店', outstanding: '0.001', unresolved_receipts: 0 }
const c = { code: 'C', receiver: '东店', outstanding: '0', unresolved_receipts: 0 }

it('keeps fully counted but unresolved transfers actionable for the exact receiving store', () => {
  expect(filterTransfers([a, b, c], '东店', 'actionable')).toEqual([a])
  expect(filterTransfers([a, b, c], '', 'pending')).toEqual([b])
  expect(filterTransfers([a, b, c], '东', 'all')).toEqual([])
  expect(filterTransfers([c], '', 'actionable')).toEqual([])
})

it('retains all pages, rejects repeats and invalid source receipts', () => {
  const first = mergeTransferPage([], '', { records: [a, b], next_after: 'B' })
  expect(mergeTransferPage(first.rows, first.next, { records: [c], next_after: null })).toEqual({ rows: [a, b, c], next: null })
  expect(() => mergeTransferPage(first.rows, 'B', { records: [b], next_after: 'B' })).toThrow()
  expect(() => mergeTransferPage([], '', { records: [a], next_after: 'C' })).toThrow()
  expect(() => mergeTransferPage([], '', { records: [{ ...a, outstanding: 'NaN' }], next_after: null })).toThrow()
})
