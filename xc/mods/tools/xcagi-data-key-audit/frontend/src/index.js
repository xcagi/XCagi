// Signed Runtime Mod SDK v1. No local storage, external scripts or HTML interpolation.
// The backend counts Unicode code points, not UTF-16 code units.
function withinCsvLimit(raw) {
  let count = 0
  for (const _ of raw) {
    if (++count > 200000) return false
  }
  return true
}

function validReceipt(result, columns) {
  if (result?.schema !== 'business_key_audit.v1' || !['pass', 'review_required'].includes(result.verdict)
      || !Number.isInteger(result.record_count) || result.record_count < 1 || result.record_count > 2000
      || !Array.isArray(result.key_columns) || result.key_columns.length !== columns.length
      || result.key_columns.some((key, index) => key !== columns[index])
      || result.record_index_base !== 1 || result.source_modified !== false
      || typeof result.source_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(result.source_sha256)
      || !Array.isArray(result.missing_key_records) || !Array.isArray(result.duplicate_groups)
      || !Number.isInteger(result.duplicate_record_count)) return false
  const seen = new Set()
  const record = (index) => {
    if (!Number.isInteger(index) || index < 1 || index > result.record_count || seen.has(index)) return false
    seen.add(index)
    return true
  }
  if (!result.missing_key_records.every(record)) return false
  let duplicates = 0
  for (const group of result.duplicate_groups) {
    if (!Array.isArray(group) || group.length < 2 || !group.every(record)) return false
    duplicates += group.length
  }
  return duplicates === result.duplicate_record_count
    && result.verdict === (seen.size ? 'review_required' : 'pass')
}

export function mount(root, sdk) {
  const node = (tag, text = '') => {
    const el = document.createElement(tag)
    el.textContent = text
    return el
  }
  const page = node('section')
  page.style.cssText = 'max-width:900px;margin:auto;padding:24px;display:grid;gap:12px'
  const title = node('h1', '业务数据主键审计')
  const description = node('p', '只读检查 CSV 数据记录的空主键与重复主键。不会修改原文件；选择文件后按原解码文本审计，手工编辑后按文本框内容审计。结果序号从第一条数据记录开始，不含表头。每次仅审计本次输入；分批结果不能证明整份数据无重复主键。')
  const file = node('input')
  file.type = 'file'
  file.accept = '.csv,text/csv'
  file.setAttribute('aria-label', '选择 CSV 文件')
  const csv = node('textarea')
  csv.rows = 8
  // A native maxlength can silently truncate a paste before validation.
  csv.placeholder = 'id,site\n001,A\n001,A'
  csv.setAttribute('aria-label', 'CSV 文本')
  const keys = node('textarea')
  keys.rows = 3
  keys.placeholder = '每行一个表头名称，例如 id 和 site'
  keys.setAttribute('aria-label', '主键列，每行一个')
  const run = node('button', '开始审计')
  run.type = 'button'
  const clear = node('button', '清空数据')
  clear.type = 'button'
  const status = node('p')
  status.setAttribute('role', 'status')
  const output = node('pre')
  output.style.cssText = 'white-space:pre-wrap;overflow-wrap:anywhere'
  page.append(title, description, file, csv, keys, run, clear, status, output)
  root.append(page)
  let generation = 0
  let fileGeneration = 0
  let filePending = false
  // A textarea normalizes CRLF/CR. Keep the decoded file intact until an explicit edit.
  let importedText = null
  let disposed = false
  const active = (token) => !disposed && !sdk.signal.aborted && token === generation
  const activeFile = (token) => !disposed && !sdk.signal.aborted && token === fileGeneration
  const resetOutput = () => { output.textContent = ''; status.textContent = '' }
  const invalidate = () => { generation += 1; resetOutput(); run.disabled = filePending }
  const cancelFile = () => { fileGeneration += 1; filePending = false; importedText = null }
  csv.addEventListener('input', () => { cancelFile(); file.value = ''; invalidate() }, { signal: sdk.signal })
  keys.addEventListener('input', invalidate, { signal: sdk.signal })
  clear.addEventListener('click', () => {
    cancelFile(); invalidate(); csv.value = ''; keys.value = ''; file.value = ''
  }, { signal: sdk.signal })
  file.addEventListener('change', async () => {
    cancelFile(); invalidate()
    const token = fileGeneration
    const selected = file.files?.[0]
    csv.value = ''
    if (!selected) return
    if (selected.size > 800000) { status.textContent = '文件超过 800000 字节，本次未审计；分批无法检查跨批重复主键'; return }
    filePending = true
    run.disabled = true
    try {
      const contents = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(await selected.arrayBuffer())
      if (!activeFile(token)) return
      if (!withinCsvLimit(contents)) {
        status.textContent = 'CSV 不得超过 200000 字符，本次未审计；分批无法检查跨批重复主键'
        return
      }
      importedText = contents
      csv.value = contents
    } catch (error) {
      if (activeFile(token)) { csv.value = ''; status.textContent = '无法读取 CSV，请使用 UTF-8 编码并检查文件大小' }
    } finally {
      if (activeFile(token)) { filePending = false; run.disabled = false }
    }
  }, { signal: sdk.signal })
  run.addEventListener('click', async () => {
    if (run.disabled) return
    const raw = importedText ?? csv.value
    const columns = keys.value.split(/\r?\n/).map(value => value.trim()).filter(Boolean)
    const token = ++generation
    resetOutput()
    if (!withinCsvLimit(raw)) {
      status.textContent = 'CSV 不得超过 200000 字符，本次未审计；分批无法检查跨批重复主键'
      return
    }
    if (!raw.trim() || columns.length < 1 || columns.length > 5 || new Set(columns).size !== columns.length) {
      status.textContent = '请输入有效 CSV 及 1 至 5 个不重复的主键列'
      return
    }
    run.disabled = true
    status.textContent = '正在审计…'
    try {
      const response = await sdk.request('/audit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ csv_text: raw, key_columns: columns })
      })
      const body = await response.json()
      if (!active(token)) return
      const result = body?.data
      if (!response.ok || body.success !== true) throw new Error(typeof body?.detail === 'string' ? body.detail : '审计失败，请核对授权与安装状态')
      if (!validReceipt(result, columns)) throw new Error('审计回执不完整，无法确认结果')
      status.textContent = result.verdict === 'pass' ? '审计通过' : '存在异常，待复核'
      output.textContent = [
        '数据记录：' + result.record_count,
        '空主键记录：' + (result.missing_key_records.join('、') || '无'),
        '重复主键组：' + (result.duplicate_groups.map(group => group.join('、')).join('；') || '无'),
        '输入及主键摘要 SHA-256：' + result.source_sha256,
        '审计范围：仅本次输入，不含其他批次',
        '未修改原始数据'
      ].join('\n')
    } catch (error) {
      if (active(token)) { status.textContent = error instanceof Error ? error.message : '审计失败，请重试'; output.textContent = '' }
    } finally {
      if (active(token)) run.disabled = false
    }
  }, { signal: sdk.signal })
  return () => { disposed = true; generation += 1; cancelFile(); csv.value = ''; keys.value = ''; file.value = ''; resetOutput(); page.remove() }
}
