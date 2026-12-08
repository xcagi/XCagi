function quantity(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})(\.[0-9]{1,3})?$/.test(value)) throw new Error('无效数量')
  const [whole, fraction = ''] = value.split('.')
  return Number(whole) * 1000 + Number(fraction.padEnd(3, '0'))
}

function label(value, maximum = 200) {
  return typeof value === 'string' && value.trim().length > 0 && value.trim().length <= maximum
}

export function reviewPacking(row, input) {
  if (!row || !input || !/^[A-Za-z0-9_-]{1,64}$/.test(input.code) || row.code !== input.code ||
      !label(input.source_ref) || !label(input.receiver) || !label(row.source_ref) || !label(row.receiver) ||
      !['箱', '托'].includes(input.unit) || !['箱', '托'].includes(row.unit) || !Array.isArray(row.receipts)) {
    throw new Error('装箱核对输入或原凭证不完整')
  }
  const expected = quantity(row.expected), accepted = quantity(row.accepted)
  const rejected = quantity(row.rejected), outstanding = quantity(row.outstanding)
  const declared = quantity(input.expected)
  if (!expected || !declared || expected !== accepted + rejected + outstanding) throw new Error('数量回执不一致')
  const codes = new Set(), evidence = new Set(), dispositions = new Set()
  let a = 0, r = 0, pending = 0
  for (const receipt of row.receipts) {
    if (!receipt || !label(receipt.code) || !label(receipt.evidence) || !label(receipt.recorded_at) ||
        codes.has(receipt.code) || evidence.has(receipt.evidence)) throw new Error('签收凭证缺失或重复')
    codes.add(receipt.code)
    evidence.add(receipt.evidence)
    const ra = quantity(receipt.accepted), rr = quantity(receipt.rejected)
    if (!ra && !rr || rr && !label(receipt.reason, 300)) throw new Error('签收数量或差异原因不完整')
    a += ra; r += rr
    if (a > accepted || r > rejected) throw new Error('签收明细超过汇总')
    if (receipt.resolution !== null) {
      const d = receipt.resolution
      if (!rr || !d || !['replacement_received','return_confirmed','variance_agreed'].includes(d.outcome) ||
          !label(d.evidence) || !label(d.note) || !label(d.recorded_at) ||
          d.evidence === receipt.evidence || dispositions.has(d.evidence)) throw new Error('差异处置凭证无效')
      dispositions.add(d.evidence)
    } else if (rr) pending++
  }
  const status = outstanding ? (row.receipts.length ? 'partial' : 'open') : rejected ? 'closed_with_discrepancy' : 'accepted'
  if (a !== accepted || r !== rejected || row.unresolved_receipts !== pending ||
      row.revision !== row.receipts.length + 1 || row.status !== status) throw new Error('签收明细与汇总不一致')
  const mismatches = []
  if (row.source_ref !== input.source_ref.trim()) mismatches.push('装箱单编号')
  if (row.receiver !== input.receiver.trim()) mismatches.push('承运代理')
  if (row.unit !== input.unit) mismatches.push('计量单位')
  else if (expected !== declared) mismatches.push('装箱数量')
  return { mismatches, state: mismatches.length ? 'mismatch' : outstanding || pending ? 'pending' : rejected ? 'resolved_variance' : 'matched',
    outstanding: row.outstanding, unresolved: pending }
}
