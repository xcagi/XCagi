function count(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})$/.test(value)) throw new Error('样品份数或瓶数须为十位以内非负整数')
  return Number(value)
}

function validateDetail(row, code) {
  if (!row || typeof code !== 'string' || row.code !== code || !/^[A-Za-z0-9_-]{1,64}$/.test(code) ||
      !['份', '瓶'].includes(row.unit) || !Number.isSafeInteger(row.revision) || row.revision < 1 ||
      !Array.isArray(row.receipts) || row.revision !== row.receipts.length + 1 ||
      typeof row.source_ref !== 'string' || !row.source_ref || typeof row.receiver !== 'string' || !row.receiver) throw new Error('收样交接单身份或版本无效')
  const expected = count(row.expected), accepted = count(row.accepted), rejected = count(row.rejected), remaining = count(row.outstanding)
  if (!expected || expected !== accepted + rejected + remaining) throw new Error('交接数量不平衡')
  const ids = new Set(), evidence = new Set()
  let a = 0, d = 0
  for (const entry of row.receipts) {
    if (!entry || typeof entry.code !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(entry.code) ||
        typeof entry.evidence !== 'string' || !entry.evidence.trim() || ids.has(entry.code) || evidence.has(entry.evidence) ||
        typeof entry.reason !== 'string' || typeof entry.recorded_at !== 'string' || !entry.recorded_at) throw new Error('原收样凭证缺失或重复')
    ids.add(entry.code); evidence.add(entry.evidence)
    const good = count(entry.accepted), bad = count(entry.rejected)
    if ((!good && !bad) || (bad && !entry.reason.trim())) throw new Error('原收样凭证数量或原因不一致')
    a += good; d += bad
    if (a > accepted || d > rejected) throw new Error('原收样凭证与汇总不一致')
  }
  if (a !== accepted || d !== rejected) throw new Error('原收样凭证与汇总不一致')
  return row
}

function buildReceipt(row, form) {
  validateDetail(row, row?.code)
  if (typeof form.code !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(form.code)) throw new Error('回执编号无效')
  const evidence = typeof form.evidence === 'string' ? form.evidence.trim() : ''
  if (!evidence || evidence.length > 200) throw new Error('须提供原实验室收样凭证号')
  if (row.receipts.some(e => e.code === form.code || e.evidence === evidence)) throw new Error('该回执编号或凭证已登记，请核对原记录')
  const received = count(form.received), accepted = count(form.accepted), seal = count(form.seal), label = count(form.label), leak = count(form.leak), other = count(form.other)
  const rejected = seal + label + leak + other
  if (!received || received !== accepted + rejected || received > count(row.outstanding)) throw new Error('实际收样量须为正、等于分类合计且不超过待确认量')
  const note = typeof form.note === 'string' ? form.note.trim() : ''
  if (note.length > 150 || (rejected && !note)) throw new Error('有差异须填写说明（最多150字）')
  const reason = rejected ? `封签破损:${seal};标签不符:${label};容器渗漏:${leak};其他:${other};说明:${note}` : note
  if (reason.length > 300) throw new Error('差异说明超出原回执限制')
  return { code: form.code, evidence, accepted: String(accepted), rejected: String(rejected), reason, revision: row.revision }
}

function receiptMatches(detail, prior, body) {
  try { validateDetail(detail, prior.code) } catch { return false }
  if (detail.source_ref !== prior.source_ref || detail.receiver !== prior.receiver || detail.subject !== prior.subject ||
      detail.unit !== prior.unit || detail.expected !== prior.expected || detail.revision <= prior.revision) return false
  const entry = detail.receipts.find(e => e.code === body.code)
  return !!entry && ['code','evidence','accepted','rejected','reason'].every(key => entry[key] === body[key])
}

export { validateDetail, buildReceipt, receiptMatches }
