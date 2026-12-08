function count(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})$/.test(value)) throw new Error('送检数量须为非负整数')
  return Number(value)
}

function codeValid(value) { return typeof value === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(value) }

function validateDetail(row, code) {
  if (!row || !codeValid(code) || row.code !== code || !['块','台'].includes(row.unit) ||
    !Number.isSafeInteger(row.revision) || row.revision < 1 || !Array.isArray(row.receipts) ||
    row.revision !== row.receipts.length + 1 || !['subject','source_ref','receiver'].every(k => typeof row[k] === 'string' && row[k].trim())) throw new Error('原交接单身份或版本无效')
  const expected=count(row.expected), accepted=count(row.accepted), rejected=count(row.rejected), remaining=count(row.outstanding)
  if (!expected || expected !== accepted+rejected+remaining) throw new Error('交接数量不平衡')
  const ids=new Set(), proofs=new Set()
  let a=0,b=0
  for (const e of row.receipts) {
    if (!e || !codeValid(e.code) || typeof e.evidence !== 'string' || !e.evidence.trim() || ids.has(e.code) || proofs.has(e.evidence) || typeof e.reason !== 'string' || typeof e.recorded_at !== 'string' || !e.recorded_at) throw new Error('原凭证无效或重复')
    ids.add(e.code); proofs.add(e.evidence)
    const good=count(e.accepted), bad=count(e.rejected)
    if ((!good&&!bad)||(bad&&!e.reason.trim())) throw new Error('原凭证数量或说明无效')
    a+=good; b+=bad
    if(a>accepted||b>rejected) throw new Error('原凭证与汇总不一致')
  }
  if(a!==accepted||b!==rejected) throw new Error('原凭证与汇总不一致')
  return row
}

function parseSerial(reason) {
  if (typeof reason !== 'string' || !reason.startsWith('SN1|')) return null
  const parts = reason.split('|')
  if (parts.length !== 4 || !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(parts[1]) ||
      !['P','F'].includes(parts[2]) || parts[3].length > 120 || /[\r\n]/.test(parts[3]) ||
      parts[3] !== parts[3].trim() || (parts[2] === 'F' && !parts[3])) throw new Error('原序列号回执格式异常')
  return { serial: parts[1], outcome: parts[2], note: parts[3] }
}
function serialHistory(row) {
  validateDetail(row, row?.code)
  const seen = new Set()
  const records = []
  let legacy = 0
  for (const entry of row.receipts) {
    const parsed = parseSerial(entry.reason)
    if (!parsed) { legacy++; continue }
    if (seen.has(parsed.serial) || entry.accepted !== (parsed.outcome === 'P' ? '1' : '0') ||
        entry.rejected !== (parsed.outcome === 'F' ? '1' : '0')) throw new Error('原序列号回执重复或数量异常')
    seen.add(parsed.serial)
    records.push({ ...parsed, code: entry.code, evidence: entry.evidence, recorded_at: entry.recorded_at })
  }
  return { records, legacy }
}
function buildReceipt(row, form) {
  const { records } = serialHistory(row)
  if (!codeValid(form.code)) throw new Error('回执编号无效')
  const evidence = typeof form.evidence === 'string' ? form.evidence.trim() : ''
  if (!evidence || evidence.length > 200) throw new Error('须提供原测试凭证')
  if (row.receipts.some(e => e.code === form.code || e.evidence === evidence)) throw new Error('该编号或凭证已登记')
  const serial = typeof form.serial === 'string' ? form.serial.trim() : ''
  const note = typeof form.note === 'string' ? form.note.trim() : ''
  const reason = 'SN1|' + serial + '|' + form.outcome + '|' + note
  parseSerial(reason)
  if (records.some(e => e.serial === serial)) throw new Error('该序列号已在本送检单登记')
  if (count(row.outstanding) < 1) throw new Error('已无待确认数量')
  return { code: form.code, evidence, accepted: form.outcome === 'P' ? '1' : '0',
    rejected: form.outcome === 'F' ? '1' : '0', reason, revision: row.revision }
}
function receiptMatches(detail, prior, body) {
  try {validateDetail(detail,prior.code); serialHistory(detail)} catch {return false}
  if(!['subject','source_ref','receiver','unit','expected'].every(k=>detail[k]===prior[k])||detail.revision<=prior.revision) return false
  const entry=detail.receipts.find(e=>e.code===body.code)
  return !!entry&&['code','evidence','accepted','rejected','reason'].every(k=>entry[k]===body[k])
}

export { validateDetail, parseSerial, serialHistory, buildReceipt, receiptMatches }
