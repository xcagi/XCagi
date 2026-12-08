function quantity(value) {
  if (typeof value !== 'string' || !/^(0|[1-9]\d{0,9})(\.\d{1,3})?$/.test(value)) throw new Error('交接数量格式异常')
  const [whole, fraction = ''] = value.split('.')
  return BigInt(whole) * 1000n + BigInt(fraction.padEnd(3, '0'))
}

function formatQuantity(value) {
  const fraction = String(value % 1000n).padStart(3, '0').replace(/0+$/, '')
  return String(value / 1000n) + (fraction ? '.' + fraction : '')
}

async function loadWaveReview(readPage, signal, maxPages = 20) {
  const rows = []
  let cursor = ''
  const groups = new Map()
  for (let pageIndex = 0; pageIndex < maxPages; pageIndex++) {
    signal.throwIfAborted()
    const page = await readPage(cursor, signal)
    signal.throwIfAborted()
    if (!Array.isArray(page?.records) || page.records.length > 50 ||
        (page.next_after !== null && typeof page.next_after !== 'string')) throw new Error('交接分页回执异常')
    let previous = cursor
    for (const row of page.records) {
      if (!row || typeof row.code !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(row.code) ||
          row.code <= previous || ![row.source_ref, row.receiver, row.subject].every(v => typeof v === 'string' && v.trim()) ||
          !['件', '箱', '托'].includes(row.unit)) throw new Error('交接记录重复、顺序或标识异常')
      previous = row.code
      const expected = quantity(row.expected), accepted = quantity(row.accepted)
      const rejected = quantity(row.rejected), outstanding = quantity(row.outstanding)
      if (expected <= 0n || expected !== accepted + rejected + outstanding ||
          !Number.isSafeInteger(row.revision) || row.revision < 1 ||
          !Number.isSafeInteger(row.unresolved_receipts) || row.unresolved_receipts < 0 ||
          row.unresolved_receipts >= row.revision || (rejected === 0n && row.unresolved_receipts > 0)) {
        throw new Error('交接数量或差异状态不一致')
      }
      if (outstanding === 0n && row.unresolved_receipts === 0) continue
      const key = JSON.stringify([row.receiver, row.subject, row.unit])
      let group = groups.get(key)
      if (!group) {
        group = { key, receiver: row.receiver, subject: row.subject, unit: row.unit, outstanding: 0n, pending: 0, discrepancies: 0 }
        groups.set(key, group)
      }
      group.outstanding += outstanding
      if (outstanding > 0n) group.pending++
      group.discrepancies += row.unresolved_receipts
      rows.push({ code: row.code, source_ref: row.source_ref, receiver: row.receiver, subject: row.subject,
        unit: row.unit, outstanding: formatQuantity(outstanding), unresolved_receipts: row.unresolved_receipts })
    }
    if (page.next_after === null) {
      return { rows, groups: Array.from(groups.values(), group => ({ ...group, outstanding: formatQuantity(group.outstanding) })) }
    }
    if (!page.records.length || page.next_after !== previous || page.next_after <= cursor) throw new Error('交接分页游标异常')
    cursor = page.next_after
  }
  throw new Error('交接记录超过本次核对上限，请在原交接工作区分批核查')
}

export { loadWaveReview }
