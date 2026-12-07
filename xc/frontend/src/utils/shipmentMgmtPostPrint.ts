import { shipmentApi, type ShipmentRecordRow } from '@/api/shipment'
export type { ShipmentRecordRow } from '@/api/shipment'

export function summarizeShipmentRecordsForAudit(
  rows: ShipmentRecordRow[] | null,
  purchaseUnit: string,
  orderId: number | null,
): {
  status: 'failed' | 'blocked' | 'success'
  total: number | null
  todayCount: number | null
  matchedRecord: ShipmentRecordRow | null
  headline: string
  detailLines: string[]
} {
  const unit = String(purchaseUnit || '').trim() || '（未填单位）'
  if (rows === null) {
    const headline = `单位「${unit}」的出货记录暂时无法核实，请在出货记录页重试查询。`
    return { status: 'failed', total: null, todayCount: null, matchedRecord: null, headline, detailLines: [headline] }
  }

  const today = new Date().toDateString()
  const todayCount = rows.filter(row => row.created_at && new Date(row.created_at).toDateString() === today).length
  const matchedRecord = rows.find(row => orderId !== null && row.id === orderId) || null
  const headline = `单位「${unit}」出货记录 ${rows.length} 条（当前列表）· 今日新增 ${todayCount} 条`
  const detailLines = [headline]
  if (matchedRecord) {
    detailLines.push(`已匹配本次任务 record_id=${orderId}，型号 ${matchedRecord.model_number || '—'}，记录状态 ${matchedRecord.status || '—'}。`)
  } else if (orderId !== null) {
    detailLines.push(`当前列表未查到本次任务 record_id=${orderId}，请按单位和记录号核对。`)
  } else {
    detailLines.push('本次任务未带回 record_id，请到出货记录页按单位与时间筛选核对。')
  }

  return {
    status: matchedRecord ? 'success' : 'blocked',
    total: rows.length,
    todayCount,
    matchedRecord,
    headline,
    detailLines,
  }
}

export async function fetchShipmentRecordsForUnit(purchaseUnit: string): Promise<ShipmentRecordRow[] | null> {
  const unit = purchaseUnit.trim()
  if (!unit) return null
  try {
    const res = await shipmentApi.getShipmentRecordsForUnit(unit)
    const rows = res?.data
    if (res?.success !== true || !Array.isArray(rows)) return null
    const matchesUnit = rows.every(row =>
      Number.isSafeInteger(row?.id) && Number(row.id) > 0 && row.purchase_unit?.trim() === unit,
    )
    return matchesUnit ? rows : null
  } catch {
    return null
  }
}
