function qty(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})(\.[0-9]{1,3})?$/.test(value)) throw new Error('数量格式无效')
  const [whole, fraction = ''] = value.split('.')
  return Number(whole) * 1000 + Number(fraction.padEnd(3, '0'))
}

function display(value) {
  return String(Math.floor(value / 1000)) + '.' + String(value % 1000).padStart(3, '0')
}

function label(value, max = 200) {
  return typeof value === 'string' && value.trim().length > 0 && value.trim().length <= max
}

export async function collectPurchaseRows(read, input, signal) {
  if (!label(input.source_ref) || !label(input.subject) || !['件', '吨'].includes(input.unit) || !qty(input.expected)) throw new Error('请输入采购单号、物料批次、有效数量及单位')
  let cursor = '', selected = []
  for (let pageNo = 0; pageNo < 100; pageNo++) {
    signal?.throwIfAborted()
    const page = await read(cursor ? '?after=' + encodeURIComponent(cursor) : '')
    signal?.throwIfAborted()
    if (!page || !Array.isArray(page.records) || page.records.length > 50) throw new Error('交接分页回执无效')
    let last = cursor
    for (const row of page.records) {
      if (!row || !/^[A-Za-z0-9_-]{1,64}$/.test(row.code) || row.code <= last) throw new Error('交接分页重复或顺序异常')
      last = row.code
      if (row.source_ref === input.source_ref.trim() && row.subject === input.subject.trim()) selected.push(row)
      if (selected.length > 50) throw new Error('匹配交接单超过50笔，请按原凭证人工分批核对')
    }
    if (page.next_after === null) {
      const details = []
      for (const row of selected) {
        signal?.throwIfAborted()
        const detail = await read('/' + encodeURIComponent(row.code))
        signal?.throwIfAborted()
        if (!detail || ['code','subject','source_ref','receiver','unit','expected','accepted','rejected','outstanding','revision','status','unresolved_receipts'].some(key => detail[key] !== row[key])) throw new Error('交接记录读取期间发生变化，请重新核对')
        details.push(detail)
      }
      return details
    }
    if (!page.records.length || page.next_after !== last || last <= cursor) throw new Error('交接分页游标无效')
    cursor = last
  }
  throw new Error('交接历史超过核对上限，未形成完整结果')
}

export function reconcilePurchase(rows, input) {
  if (!Array.isArray(rows) || !label(input.source_ref) || !label(input.subject) || !['件', '吨'].includes(input.unit)) throw new Error('采购核对输入无效')
  const target = qty(input.expected)
  if (!target || rows.length > 50) throw new Error('采购数量或记录范围无效')
  const codes = new Set(), receiptEvidence = new Set(), dispositionEvidence = new Set(), duplicates = new Set(), units = new Set()
  let expected = 0, accepted = 0, rejected = 0, outstanding = 0, unresolved = 0
  for (const row of rows) {
    if (!row || !/^[A-Za-z0-9_-]{1,64}$/.test(row.code) || codes.has(row.code) || row.source_ref !== input.source_ref.trim() || row.subject !== input.subject.trim() || !label(row.receiver) || !['件','吨'].includes(row.unit) || !Array.isArray(row.receipts)) throw new Error('交接单身份或原凭证无效')
    codes.add(row.code); units.add(row.unit)
    const e = qty(row.expected), a = qty(row.accepted), r = qty(row.rejected), o = qty(row.outstanding)
    if (!e || e !== a + r + o) throw new Error('交接单数量汇总异常')
    let sa = 0, sr = 0, pending = 0
    const local = new Set(), localEvidence = new Set(), localDispositions = new Set()
    for (const receipt of row.receipts) {
      if (!receipt || !label(receipt.code) || !label(receipt.evidence) || !label(receipt.recorded_at) || local.has(receipt.code) || localEvidence.has(receipt.evidence)) throw new Error('验收凭证缺失或重复')
      local.add(receipt.code); localEvidence.add(receipt.evidence)
      if (receiptEvidence.has(receipt.evidence) || dispositionEvidence.has(receipt.evidence)) duplicates.add(receipt.evidence)
      receiptEvidence.add(receipt.evidence)
      const ra = qty(receipt.accepted), rr = qty(receipt.rejected)
      if ((!ra && !rr) || (rr && !label(receipt.reason, 300))) throw new Error('验收数量或差异原因无效')
      sa += ra; sr += rr
      if (sa > a || sr > r) throw new Error('验收明细超过汇总')
      if (receipt.resolution === null) { if (rr) pending++ }
      else {
        const d = receipt.resolution
        if (!rr || !d || !['replacement_received','return_confirmed','variance_agreed'].includes(d.outcome) || !label(d.evidence) || !label(d.note) || !label(d.recorded_at) || d.evidence === receipt.evidence || localDispositions.has(d.evidence)) throw new Error('差异处置凭证无效')
        localDispositions.add(d.evidence)
        if (dispositionEvidence.has(d.evidence) || receiptEvidence.has(d.evidence)) duplicates.add(d.evidence)
        dispositionEvidence.add(d.evidence)
      }
    }
    const status = o ? (row.receipts.length ? 'partial' : 'open') : r ? 'closed_with_discrepancy' : 'accepted'
    if (sa !== a || sr !== r || pending !== row.unresolved_receipts || row.revision !== row.receipts.length + 1 || row.status !== status) throw new Error('验收明细与汇总不一致')
    if (row.unit === input.unit) { expected += e; accepted += a; rejected += r; outstanding += o }
    unresolved += pending
  }
  const unitMismatch = [...units].some(unit => unit !== input.unit)
  const state = !rows.length ? 'missing' : unitMismatch || duplicates.size || expected > target ? 'exception' : expected < target || outstanding || unresolved ? 'pending' : rejected ? 'resolved_variance' : 'matched'
  return {state, unitMismatch, duplicates: [...duplicates], expected: display(expected), accepted: display(accepted), rejected: display(rejected), outstanding: display(outstanding), unregistered: display(Math.max(0, target - expected)), overregistered: display(Math.max(0, expected - target)), unresolved}
}
