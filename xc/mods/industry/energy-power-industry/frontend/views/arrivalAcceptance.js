function count(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})$/.test(value)) throw new Error('台、套数量须为非负整数且不超过十位')
  return Number(value)
}

function buildReceipt(row, form) {
  if (!row || !['台', '套'].includes(row.unit) || !Number.isSafeInteger(row.revision) || row.revision < 1) throw new Error('交接单或版本不适用')
  if (typeof form.code !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(form.code)) throw new Error('回执编号无效')
  if (typeof form.evidence !== 'string' || !form.evidence.trim() || form.evidence.trim().length > 200) throw new Error('须提供原到场验收凭证号')
  const arrived = count(form.arrived), qualified = count(form.qualified), damaged = count(form.damaged), accessories = count(form.accessories), documents = count(form.documents)
  const rejected = damaged + accessories + documents
  if (!arrived || qualified + rejected !== arrived) throw new Error('实际到场量必须为正且等于各分类之和')
  if (arrived > count(row.outstanding)) throw new Error('实际到场量超过待确认量')
  const note = typeof form.note === 'string' ? form.note.trim() : ''
  if (note.length > 180 || (rejected > 0 && !note)) throw new Error('有差异须填写说明（最多180字）')
  const reason = rejected ? `外观损伤:${damaged};附件不齐:${accessories};资料不齐:${documents};说明:${note}` : note
  if (reason.length > 300) throw new Error('差异说明超出原回执限制')
  return { code: form.code, evidence: form.evidence.trim(), accepted: String(qualified), rejected: String(rejected), reason, revision: row.revision }
}

function receiptMatches(entry, body) {
  return !!entry && ['code','evidence','accepted','rejected','reason'].every(key => entry[key] === body[key])
}

export { buildReceipt, receiptMatches }
