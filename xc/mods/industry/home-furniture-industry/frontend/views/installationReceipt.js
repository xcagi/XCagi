const codePattern = /^[A-Za-z0-9_-]{1,64}$/
const quantity = value => {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})(\.0{1,3})?$/.test(value)) throw new Error('点收数量须为整数件或套')
  return Number(value)
}
const label = value => {
  if (typeof value !== 'string' || !value || value !== value.trim() || value.length > 200 || /[\u0000-\u001f\u007f]/.test(value)) throw new Error('标签或凭证无效')
  return value
}
export function validateDetail(row, code) {
  if (!row || typeof code !== 'string' || !codePattern.test(code) || row.code !== code || !['件','套'].includes(row.unit) || !Array.isArray(row.receipts) || row.revision !== row.receipts.length + 1) throw new Error('原交接单无效')
  for (const key of ['subject','source_ref','receiver']) label(row[key])
  const [expected,accepted,rejected,outstanding] = ['expected','accepted','rejected','outstanding'].map(k=>quantity(row[k]))
  if (!expected || expected !== accepted + rejected + outstanding) throw new Error('原单数量不平衡')
  return row
}
export function buildReceipt(row, form) {
  validateDetail(row,row.code)
  if (typeof form.code !== 'string' || !codePattern.test(form.code)) throw new Error('回执编号无效')
  const evidence=label(form.evidence), actual=label(form.label)
  if (row.receipts.some(r=>r.code===form.code || r.evidence===evidence)) throw new Error('原回执编号或凭证已使用')
  const [total,damage,incomplete]=['total','damage','incomplete'].map(k=>quantity(form[k]))
  if (!total || total>quantity(row.outstanding) || damage+incomplete>total || (actual!==row.subject && damage+incomplete)) throw new Error('数量不平衡；错标签请整笔记为差异')
  const rejected=actual===row.subject?damage+incomplete:total
  const reason='HF1|'+JSON.stringify([actual,damage,incomplete])
  if (reason.length>300) throw new Error('回执明细超过原账本限制')
  return {code:form.code,evidence,accepted:String(total-rejected),rejected:String(rejected),reason,revision:row.revision}
}
export function recovery(current,original,body) {
  validateDetail(current,original.code)
  if (['subject','source_ref','receiver','unit','expected'].some(k=>current[k]!==original[k])) return 'conflict'
  const matches=current.receipts.filter(r=>r.code===body.code || r.evidence===body.evidence)
  if (matches.length) {
    const r=matches[0]
    return matches.length===1 && ['code','evidence','reason'].every(k=>r[k]===body[k]) &&
      quantity(r.accepted)===quantity(body.accepted) && quantity(r.rejected)===quantity(body.rejected) ? 'confirmed':'conflict'
  }
  return current.revision===body.revision ? 'retry':'conflict'
}
