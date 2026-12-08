function milli(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})(\.[0-9]{1,3})?$/.test(value)) {
    throw new Error('重量须为非负千克数，最多三位小数')
  }
  const [whole, fraction = ''] = value.split('.')
  return Number(whole) * 1000 + Number(fraction.padEnd(3, '0'))
}

function weight(value) {
  const whole = Math.floor(value / 1000)
  const fraction = String(value % 1000).padStart(3, '0').replace(/0+$/, '')
  return fraction ? `${whole}.${fraction}` : String(whole)
}

function calculateWeighing(row, gross, tare, rejected) {
  if (!row || row.unit !== '千克') throw new Error('仅千克交接单可使用称重验收')
  const g = milli(gross), t = milli(tare), r = milli(rejected)
  const net = g - t
  if (net <= 0) throw new Error('毛重必须大于皮重')
  if (r > net) throw new Error('拒收重量不能超过净重')
  if (net > milli(row.outstanding)) throw new Error('净重超过当前待确认量')
  return { net: weight(net), accepted: weight(net - r), rejected: weight(r) }
}

function receiptMatches(entry, body) {
  return entry?.code === body.code && entry.evidence === body.evidence &&
    entry.accepted === body.accepted && entry.rejected === body.rejected &&
    entry.reason === body.reason
}

export { calculateWeighing, receiptMatches }
