// Existing handover GET is the only source. No stock writes or duplicate records.
export function mergeTransferPage(previous, after, page) {
  if (!Array.isArray(page?.records) || !(page.next_after === null || typeof page.next_after === 'string')) throw new Error('调拨分页回执无效')
  let last = after
  for (const row of page.records) {
    if (typeof row?.code !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(row.code) || row.code <= last ||
        typeof row.receiver !== 'string' || typeof row.outstanding !== 'string' ||
        !/^(0|[1-9][0-9]*)(\.[0-9]{1,3})?$/.test(row.outstanding) ||
        !Number.isSafeInteger(row.unresolved_receipts) || row.unresolved_receipts < 0) throw new Error('调拨单据或分页顺序无效')
    last = row.code
  }
  if (page.next_after !== null && (!page.records.length || page.next_after !== last || last <= after)) throw new Error('调拨分页游标无效')
  return { rows: [...previous, ...page.records], next: page.next_after }
}

export function filterTransfers(rows, receiver, mode) {
  return rows.filter(row => {
    const pending = Number(row.outstanding) > 0
    const disputed = row.unresolved_receipts > 0
    return (!receiver || row.receiver === receiver) &&
      (mode === 'all' || (mode === 'pending' && pending) || (mode === 'disputed' && disputed) ||
       (mode === 'actionable' && (pending || disputed)))
  })
}
