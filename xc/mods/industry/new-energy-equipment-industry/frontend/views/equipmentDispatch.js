function parseMarker(reason) {
  if (typeof reason !== 'string' || !reason.startsWith('NE1|')) return null
  const value = JSON.parse(reason.slice(4))
  if (!Array.isArray(value) || value.length !== 6 || typeof value[0] !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(value[0]) ||
      typeof value[1] !== 'string' || !value[1] || value[1].length > 200 ||
      !value.slice(2,5).every(v => v === 'Y' || v === 'N') || typeof value[5] !== 'string') throw new Error('历史设备回执格式异常，须核对原凭证')
  return value
}

function integer(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,9})$/.test(value)) throw new Error('台/套交接须为整数')
  return Number(value)
}

function classifyReceipt(row, body) {
  if (!row || !Array.isArray(row.receipts)) throw new Error('原单回执缺失')
  const hits = row.receipts.filter(entry => entry.code === body.code || entry.evidence === body.evidence)
  if (!hits.length) return 'absent'
  return hits.length === 1 && ['code','evidence','accepted','rejected','reason'].every(key => hits[0][key] === body[key]) ? 'matched' : 'conflict'
}

function buildReceipt(row, form) {
  if (!row || !['台','套'].includes(row.unit) || !Number.isSafeInteger(row.revision) || row.revision < 1 ||
      !Array.isArray(row.receipts) || typeof row.subject !== 'string' || !row.subject) throw new Error('交接单不适用')
  const [expected, accepted, rejected, outstanding] = ['expected','accepted','rejected','outstanding'].map(k => integer(row[k]))
  if (!outstanding || accepted + rejected + outstanding !== expected) throw new Error('原交接数量不足或不平衡')
  if (typeof form.code !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(form.code)) throw new Error('回执编号无效')
  const clean = (value, limit, label) => {
    if (typeof value !== 'string' || !value.trim() || value.trim().length > limit || /[\r\n]/.test(value)) throw new Error(label + '无效')
    return value.trim()
  }
  const evidence = clean(form.evidence, 200, '原出厂凭证')
  const serial = clean(form.serial, 64, '设备序列号')
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(serial)) throw new Error('设备序列号格式无效')
  const actual = clean(form.actual, 200, '实际型号及批次')
  const flags = [form.packing, form.documents, form.report]
  if (!flags.every(v => v === 'Y' || v === 'N')) throw new Error('逐项确认装箱、资料和测试记录')
  const passed = actual === row.subject && flags.every(v => v === 'Y')
  const note = typeof form.note === 'string' ? form.note.trim() : ''
  if (note.length > 120 || /[\r\n]/.test(note) || (!passed && !note)) throw new Error('有差异须说明，最多120字符')
  const reason = 'NE1|' + JSON.stringify([serial,actual,...flags,note])
  if (reason.length > 300) throw new Error('原回执字段最多300字符，请缩短备注或使用通用交接并保留原单')
  const body = {code:form.code,evidence,accepted:passed?'1':'0',rejected:passed?'0':'1',reason,revision:row.revision}
  if (classifyReceipt(row,body) !== 'absent') throw new Error('该回执编号或凭证已登记，请核对原单')
  for (const entry of row.receipts) {
    const marker = parseMarker(entry.reason)
    if (marker && marker[0] === serial) throw new Error('同一交接单已有该设备序列号，须核对原回执或办理差异处置')
  }
  return body
}

export { buildReceipt, classifyReceipt, parseMarker }
