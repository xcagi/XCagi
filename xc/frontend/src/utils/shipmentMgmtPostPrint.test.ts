import { afterEach, describe, expect, it, vi } from 'vitest'
import { shipmentApi } from '@/api/shipment'
import { fetchShipmentRecordsForUnit, summarizeShipmentRecordsForAudit } from './shipmentMgmtPostPrint'

describe('shipmentMgmtPostPrint', () => {
  afterEach(() => vi.restoreAllMocks())
  const rows = [
    {
      id: 42,
      purchase_unit: '客户A',
      model_number: 'M1',
      status: 'printed',
      created_at: new Date().toISOString(),
    },
    {
      id: 1,
      purchase_unit: '客户A',
      model_number: 'M0',
      status: 'draft',
      created_at: '2020-01-01T00:00:00.000Z',
    },
  ]

  it('summarizes totals and today count', () => {
    const r = summarizeShipmentRecordsForAudit(rows, '客户A', 42)
    expect(r.status).toBe('success')
    expect(r.total).toBe(2)
    expect(r.todayCount).toBeGreaterThanOrEqual(1)
    expect(r.matchedRecord?.id).toBe(42)
    expect(r.headline).toContain('客户A')
  })

  it('handles missing order id', () => {
    const r = summarizeShipmentRecordsForAudit(rows, '', null)
    expect(r.detailLines.some((l) => l.includes('未带回 record_id'))).toBe(true)
  })

  it('handles empty rows', () => {
    const r = summarizeShipmentRecordsForAudit([], '单位', null)
    expect(r.status).toBe('blocked')
    expect(r.total).toBe(0)
    expect(r.matchedRecord).toBeNull()
  })

  it('only treats an explicitly successful empty response as zero records', async () => {
    const read = vi.spyOn(shipmentApi, 'getShipmentRecordsForUnit')
    read.mockResolvedValueOnce({ success: true, data: [] })
    expect(await fetchShipmentRecordsForUnit('客户A')).toEqual([])
    read.mockResolvedValueOnce({ success: false, data: [] })
    read.mockRejectedValueOnce(new Error('offline'))
    read.mockResolvedValueOnce({ success: true, data: rows })
    for (const unit of ['客户A', '客户A', '客户B']) {
      const result = summarizeShipmentRecordsForAudit(await fetchShipmentRecordsForUnit(unit), unit, 42)
      expect(result).toMatchObject({ status: 'failed', total: null, matchedRecord: null })
      expect(result.detailLines.join('')).not.toContain('0 条')
    }
  })

  it('does not match a different record to the original order', () => {
    const result = summarizeShipmentRecordsForAudit(rows, '客户A', 99)
    expect(result).toMatchObject({ status: 'blocked', matchedRecord: null })
    expect(result.detailLines.join('')).toContain('未查到本次任务 record_id=99')
  })
})
