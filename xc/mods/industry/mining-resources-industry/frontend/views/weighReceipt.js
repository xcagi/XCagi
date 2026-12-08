function units(v) {
  if (typeof v !== 'string' || !/^(0|[1-9][0-9]{0,9})(\.[0-9]{1,3})?$/.test(v)) throw new Error('吨数须为非负十位以内整数及最多三位小数')
  const [whole, fraction = ''] = v.split('.')
  return Number(whole) * 1000 + Number(fraction.padEnd(3, '0'))
}

function tonnes(n) {
  return String(Math.floor(n / 1000)) + (n % 1000 ? '.' + String(n % 1000).padStart(3, '0').replace(/0+$/, '') : '')
}

function validCode(v) { return typeof v === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(v) }

function validateDetail(row, code) {
  if (!row || !validCode(code) || row.code !== code || row.unit !== '吨' ||
      !Number.isSafeInteger(row.revision) || row.revision < 1 ||
      !Array.isArray(row.receipts) || row.revision !== row.receipts.length + 1 ||
      !['source_ref', 'receiver', 'subject'].every(k => typeof row[k] === 'string' && row[k].trim())) throw new Error('交接单身份或版本无效')
  const expected = units(row.expected), accepted = units(row.accepted), rejected = units(row.rejected)
  if (!expected || expected !== accepted + rejected + units(row.outstanding)) throw new Error('交接重量不平衡')
  let a = 0, d = 0
  const ids = new Set(), evidence = new Set()
  for (const entry of row.receipts) {
    if (!entry || !validCode(entry.code) || typeof entry.evidence !== 'string' || !entry.evidence.trim() ||
        ids.has(entry.code) || evidence.has(entry.evidence) || typeof entry.reason !== 'string' ||
        typeof entry.recorded_at !== 'string' || !entry.recorded_at) throw new Error('原复磅凭证缺失或重复')
    ids.add(entry.code); evidence.add(entry.evidence)
    const good = units(entry.accepted), bad = units(entry.rejected)
    if (!(good + bad) || (bad && !entry.reason.trim())) throw new Error('原复磅凭证数量或原因无效')
    a += good; d += bad
    if (a > accepted || d > rejected) throw new Error('原复磅凭证与汇总不一致')
  }
  if (a !== accepted || d !== rejected) throw new Error('原复磅凭证与汇总不一致')
  return row
}

function buildReceipt(row, form) {
  validateDetail(row, row?.code)
  if (!validCode(form.code)) throw new Error('回执编号无效')
  const evidence = typeof form.evidence === 'string' ? form.evidence.trim() : ''
  if (!evidence || evidence.length > 200 || row.receipts.some(e => e.code === form.code || e.evidence === evidence)) throw new Error('原复磅凭证缺失或已登记')
  const gross = units(form.gross), tare = units(form.tare), accepted = units(form.accepted), rejected = units(form.rejected)
  const net = gross - tare
  if (net <= 0 || net !== accepted + rejected || net > units(row.outstanding)) throw new Error('净重须为正、等于合格与差异之和且不超过待确认量')
  const note = typeof form.note === 'string' ? form.note.trim() : ''
  if (note.length > 150 || (rejected && !note)) throw new Error('有差异须填写说明（最多150字）')
  const reason = `复磅毛重:${tonnes(gross)}吨;皮重:${tonnes(tare)}吨;净重:${tonnes(net)}吨;说明:${note}`.trimEnd()
  return { code: form.code, evidence, accepted: tonnes(accepted), rejected: tonnes(rejected), reason, revision: row.revision }
}

function receiptMatches(detail, prior, body) {
  try {
    validateDetail(detail, prior.code)
    if (detail.source_ref !== prior.source_ref || detail.receiver !== prior.receiver || detail.subject !== prior.subject ||
        detail.unit !== prior.unit || detail.expected !== prior.expected || detail.revision <= prior.revision) return false
    const entry = detail.receipts.find(e => e.code === body.code)
    return !!entry && entry.evidence === body.evidence && entry.reason === body.reason &&
      units(entry.accepted) === units(body.accepted) && units(entry.rejected) === units(body.rejected)
  } catch { return false }
}

export { validateDetail, buildReceipt, receiptMatches }
