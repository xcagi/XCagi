import { expect, it } from 'vitest'
import { reviewPacking } from '../../../../mods/industry/import-export-industry/frontend/views/packingReview.js'

const row = {
  "code": "D-1",
  "source_ref": "PL-1",
  "receiver": "代理A",
  "unit": "箱",
  "expected": "3.125",
  "accepted": "2.125",
  "rejected": "1",
  "outstanding": "0",
  "revision": 2,
  "status": "closed_with_discrepancy",
  "unresolved_receipts": 1,
  "receipts": [
    {
      "code": "R-1",
      "evidence": "POD-1",
      "accepted": "2.125",
      "rejected": "1",
      "reason": "短装",
      "recorded_at": "2026-12-08",
      "resolution": null
    }
  ]
}
const input = {
  "code": "D-1",
  "source_ref": "PL-1",
  "receiver": "代理A",
  "unit": "箱",
  "expected": "3.125"
}
const resolved = {
  "code": "D-1",
  "source_ref": "PL-1",
  "receiver": "代理A",
  "unit": "箱",
  "expected": "3.125",
  "accepted": "2.125",
  "rejected": "1",
  "outstanding": "0",
  "revision": 2,
  "status": "closed_with_discrepancy",
  "unresolved_receipts": 0,
  "receipts": [
    {
      "code": "R-1",
      "evidence": "POD-1",
      "accepted": "2.125",
      "rejected": "1",
      "reason": "短装",
      "recorded_at": "2026-12-08",
      "resolution": {
        "outcome": "variance_agreed",
        "evidence": "ACK-2",
        "note": "确认短装",
        "recorded_at": "2026-12-08"
      }
    }
  ]
}
const clean = {
  "code": "D-1",
  "source_ref": "PL-1",
  "receiver": "代理A",
  "unit": "箱",
  "expected": "3.125",
  "accepted": "3.125",
  "rejected": "0",
  "outstanding": "0",
  "revision": 2,
  "status": "accepted",
  "unresolved_receipts": 0,
  "receipts": [
    {
      "code": "R-1",
      "evidence": "POD-1",
      "accepted": "3.125",
      "rejected": "0",
      "reason": "",
      "recorded_at": "2026-12-08",
      "resolution": null
    }
  ]
}
const partial = {
  "code": "D-1",
  "source_ref": "PL-1",
  "receiver": "代理A",
  "unit": "箱",
  "expected": "3.125",
  "accepted": "1.125",
  "rejected": "1",
  "outstanding": "1",
  "revision": 2,
  "status": "partial",
  "unresolved_receipts": 1,
  "receipts": [
    {
      "code": "R-1",
      "evidence": "POD-1",
      "accepted": "1.125",
      "rejected": "1",
      "reason": "短装",
      "recorded_at": "2026-12-08",
      "resolution": null
    }
  ]
}

it('distinguishes matching, partial, unresolved and historically resolved variance', () => {
  expect(reviewPacking(row, input).state).toBe('pending')
  expect(reviewPacking(resolved, input).state).toBe('resolved_variance')
  expect(reviewPacking(clean, input).state).toBe('matched')
  expect(reviewPacking(partial, input).state).toBe('pending')
})

it('checks independent source, carrier, unit and exact decimal quantity', () => {
  expect(reviewPacking(row, {...input, expected: '3.124'}).mismatches).toEqual(['装箱数量'])
  expect(reviewPacking(row, {...input, unit: '托', expected: '1'}).mismatches).toEqual(['计量单位'])
  expect(reviewPacking(row, {...input, source_ref: 'PL', receiver: '代理'}).mismatches).toEqual(['装箱单编号','承运代理'])
  expect(() => reviewPacking(row, {...input, code: 'D-2'})).toThrow()
  expect(() => reviewPacking(row, {...input, expected: '3.1251'})).toThrow()
  expect(() => reviewPacking(row, {...input, expected: '0'})).toThrow()
})

it('rejects inconsistent or duplicated authoritative evidence', () => {
  expect(() => reviewPacking({...row, unresolved_receipts: 0}, input)).toThrow()
  expect(() => reviewPacking({...row, receipts: [row.receipts[0],row.receipts[0]]}, input)).toThrow()
  expect(() => reviewPacking({...resolved, receipts: [{...resolved.receipts[0],resolution: {...resolved.receipts[0].resolution,evidence:'POD-1'}}]},input)).toThrow()
  expect(() => reviewPacking({...row, revision: 4}, input)).toThrow()
})

it('allows the full 300-character reason supported by the original receipt API', () => {
  expect(reviewPacking({...row, receipts: [{...row.receipts[0], reason: '差'.repeat(300)}]}, input).state).toBe('pending')
  expect(() => reviewPacking({...row, receipts: [{...row.receipts[0], reason: '差'.repeat(301)}]}, input)).toThrow()
})
