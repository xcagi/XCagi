function pieces(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})$/.test(value)) throw new Error('件/套数量须为非负整数')
  return Number(value)
}

function validCode(value) { return typeof value === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(value) }

function validateDetail(row, code) {
  if (!row || !validCode(code) || row.code !== code || !['件', '套'].includes(row.unit) ||
      !Number.isSafeInteger(row.revision) || row.revision < 1 || !Array.isArray(row.receipts) ||
      row.revision !== row.receipts.length + 1 ||
      !['source_ref', 'receiver', 'subject'].every(k => typeof row[k] === 'string' && row[k].trim())) throw new Error('交接单身份或版本无效')
  const expected = pieces(row.expected), accepted = pieces(row.accepted), rejected = pieces(row.rejected)
  if (!expected || expected !== accepted + rejected + pieces(row.outstanding)) throw new Error('交接数量不平衡')
  const codes = new Set(), proofs = new Set()
  let good = 0, bad = 0
  for (const entry of row.receipts) {
    if (!entry || !validCode(entry.code) || typeof entry.evidence !== 'string' || !entry.evidence.trim() ||
        codes.has(entry.code) || proofs.has(entry.evidence) || typeof entry.reason !== 'string' ||
        typeof entry.recorded_at !== 'string' || !entry.recorded_at) throw new Error('历史凭证缺失或重复')
    codes.add(entry.code); proofs.add(entry.evidence)
    const a = pieces(entry.accepted), d = pieces(entry.rejected)
    if (!(a + d) || (d && !entry.reason.trim())) throw new Error('历史凭证数量或原因无效')
    good += a; bad += d
    if (good > accepted || bad > rejected) throw new Error('历史凭证与汇总不一致')
  }
  if (good !== accepted || bad !== rejected) throw new Error('历史凭证与汇总不一致')
  return row
}

function buildReceipt(row, form) {
  validateDetail(row, row?.code)
  const evidence = typeof form.evidence === 'string' ? form.evidence.trim() : ''
  if (!validCode(form.code) || !evidence || evidence.length > 200 ||
      row.receipts.some(e => e.code === form.code || e.evidence === evidence)) throw new Error('回执编号或原质检凭证无效或重复')
  const inspected = pieces(form.inspected), accepted = pieces(form.accepted)
  const rework = pieces(form.rework), scrap = pieces(form.scrap), rejected = rework + scrap
  if (!inspected || inspected !== accepted + rejected || inspected > pieces(row.outstanding)) throw new Error('实检量须等于合格、返工候选及报废候选之和且不超过待确认量')
  const note = typeof form.note === 'string' ? form.note.trim() : ''
  if (note.length > 150 || (rejected && !note)) throw new Error('存在差异须填写原因（最多150字）')
  const reason = `实检:${inspected};首检合格:${accepted};返工候选:${rework};报废候选:${scrap};说明:${note}`.trimEnd()
  return { code: form.code, evidence, accepted: String(accepted), rejected: String(rejected), reason, revision: row.revision }
}

function receiptMatches(detail, prior, body) {
  try {
    validateDetail(detail, prior.code)
    if (['source_ref','receiver','subject','unit','expected'].some(k => detail[k] !== prior[k]) ||
        detail.revision <= prior.revision) return false
    const entry = detail.receipts.find(e => e.code === body.code)
    return !!entry && ['evidence','accepted','rejected','reason'].every(k => entry[k] === body[k])
  } catch { return false }
}

export { validateDetail, buildReceipt, receiptMatches }
