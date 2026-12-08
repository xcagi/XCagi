function milli(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})(\.[0-9]{1,3})?$/.test(value)) throw new Error('无效数量回执')
  const [whole, fraction = ''] = value.split('.')
  return BigInt(whole) * 1000n + BigInt(fraction.padEnd(3, '0'))
}

function decimal(value) {
  const part = String(value % 1000n).padStart(3, '0').replace(/0+$/, '')
  return String(value / 1000n) + (part ? '.' + part : '')
}

function summarizePlan(rows, source) {
  if (!source || !Array.isArray(rows) || rows.length > 200) throw new Error('核对范围无效或超限')
  const seen = new Set(), totals = new Map()
  for (const row of rows) {
    if (!row || row.source_ref !== source || !/^[A-Za-z0-9_-]{1,64}$/.test(row.code || '') || seen.has(row.code) ||
        !['千克', '箱'].includes(row.unit) || !Number.isSafeInteger(row.unresolved_receipts) || row.unresolved_receipts < 0 ||
        !Number.isSafeInteger(row.revision) || row.revision < 1 || row.unresolved_receipts >= row.revision) throw new Error('收储单身份、单位或差异计数不一致')
    seen.add(row.code)
    const expected = milli(row.expected), accepted = milli(row.accepted), rejected = milli(row.rejected), outstanding = milli(row.outstanding)
    if (!expected || expected !== accepted + rejected + outstanding || (!rejected && row.unresolved_receipts)) throw new Error('数量不平衡或差异不一致')
    const status = outstanding ? (row.revision === 1 ? 'open' : 'partial') : (rejected ? 'closed_with_discrepancy' : 'accepted')
    if (row.status !== status) throw new Error('收储状态与数量不一致')
    const t = totals.get(row.unit) || { expected: 0n, accepted: 0n, rejected: 0n, outstanding: 0n, batches: 0, pendingBatches: 0, unresolved: 0 }
    t.expected += expected; t.accepted += accepted; t.rejected += rejected; t.outstanding += outstanding
    t.batches++; if (outstanding) t.pendingBatches++
    t.unresolved += row.unresolved_receipts
    if (!Number.isSafeInteger(t.unresolved)) throw new Error('差异计数超限')
    totals.set(row.unit, t)
  }
  return Array.from(totals, ([unit, t]) => ({ unit, batches: t.batches, pendingBatches: t.pendingBatches, unresolved: t.unresolved,
    expected: decimal(t.expected), accepted: decimal(t.accepted), rejected: decimal(t.rejected), outstanding: decimal(t.outstanding) }))
}

async function collectPlan(source, readPage) {
  if (typeof source !== 'string' || !source.trim() || source !== source.trim() || source.length > 200) throw new Error('请填写收储计划号')
  const rows = [], seen = new Set()
  let after = ''
  for (let page = 0; page < 4; page++) {
    const result = await readPage(after)
    if (!result || !Array.isArray(result.records) || result.records.length > 50 ||
        !(result.next_after === null || typeof result.next_after === 'string')) throw new Error('分页回执无效')
    if (after && result.records.length === 0) throw new Error('续页缺少已声明的收储单，请重新核对计划')
    for (const row of result.records) {
      if (!row || typeof row.code !== 'string' || row.code <= after || seen.has(row.code)) throw new Error('重复或倒序分页回执')
      seen.add(row.code); after = row.code; rows.push(row)
    }
    if (result.next_after === null) return { rows, totals: summarizePlan(rows, source) }
    if (result.records.length !== 50 || result.next_after !== after) throw new Error('分页游标不一致')
  }
  throw new Error('收储计划超过200笔，无法完整核对，请在原交接工作区分批复核')
}

function resolutionBody(receipt, form) {
  if (!receipt || receipt.resolution !== null || milli(receipt.rejected) <= 0n) throw new Error('该回执没有待处置差异')
  if (!['replacement_received', 'return_confirmed', 'variance_agreed'].includes(form.outcome)) throw new Error('请选择实际处置结果')
  const evidence = typeof form.evidence === 'string' ? form.evidence.trim() : '', note = typeof form.note === 'string' ? form.note.trim() : ''
  if (!evidence || evidence.length > 200 || evidence === receipt.evidence || !note || note.length > 200) throw new Error('须提供独立处置凭证和说明')
  return { outcome: form.outcome, evidence, note }
}

function resolutionMatches(detail, row, receipt, body) {
  if (!detail || detail.code !== row.code || detail.source_ref !== row.source_ref || !Array.isArray(detail.receipts)) return false
  const matches = detail.receipts.filter(r => r.code === receipt.code)
  if (matches.length !== 1) return false
  const r = matches[0], s = r.resolution
  return r.evidence === receipt.evidence && r.accepted === receipt.accepted && r.rejected === receipt.rejected &&
    r.reason === receipt.reason && typeof receipt.recorded_at === 'string' && !!receipt.recorded_at &&
    r.recorded_at === receipt.recorded_at && !!s && s.receipt === receipt.code && typeof s.recorded_at === 'string' && !!s.recorded_at &&
    s.outcome === body.outcome && s.evidence === body.evidence && s.note === body.note
}

export { summarizePlan, collectPlan, resolutionBody, resolutionMatches }
