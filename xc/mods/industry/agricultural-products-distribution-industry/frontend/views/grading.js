function milli(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})(\.[0-9]{1,3})?$/.test(value)) throw new Error('请输入非负千克数，最多三位小数')
  const [whole, fraction = ''] = value.split('.')
  return Number(whole) * 1000 + Number(fraction.padEnd(3, '0'))
}

function decimal(value) {
  const part = String(value % 1000).padStart(3, '0').replace(/0+$/, '')
  return String(Math.floor(value / 1000)) + (part ? '.' + part : '')
}

function gradeReceipt(row, form) {
  if (!row || row.unit !== '千克') throw new Error('仅千克交接单适用分级验收')
  const net = milli(form.net), normal = milli(form.normal), downgraded = milli(form.downgraded), rejected = milli(form.rejected)
  if (net <= 0 || normal + downgraded + rejected !== net) throw new Error('实收净重必须为正且等于各级重量之和')
  if (net > milli(row.outstanding)) throw new Error('实收净重超过当前待确认量')
  return { accepted: decimal(normal + downgraded), rejected: decimal(rejected) }
}

function receiptMatches(entry, body) {
  return !!entry && entry.code === body.code && entry.evidence === body.evidence &&
    entry.accepted === body.accepted && entry.rejected === body.rejected && entry.reason === body.reason
}

export { gradeReceipt, receiptMatches }
