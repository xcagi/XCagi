import './workspace.css'

const stages = { incoming: '来料检验', process: '过程检验', final: '成品检验' }
const states = {
  pending: '待检验', accepted: '抽检合格', nonconforming: '不合格待遏制',
  contained: '待整改', awaiting_verification: '待验证', closed: '整改已关闭',
}
const nextActions = {
  pending: ['inspect', '登记抽检结果'], nonconforming: ['contain', '登记遏制措施'],
  contained: ['correct', '提交整改措施'], awaiting_verification: ['verify', '验证整改效果'],
}
const dispositions = {
  release_after_rework: '返工后放行', return_to_supplier: '退回供应商',
  scrap: '报废', concession: '让步接收',
}
const eventNames = { create: '建立检验单', inspect: '抽样检验', contain: '遏制处置', correct: '原因分析与整改', verify: '效果验证' }
const fields = {
  stage: '检验阶段', batch_no: '批次号', product: '产品或物料', standard: '检验标准及版本',
  lot_size: '批量', sample_size: '抽样数', accept_limit: '允许不合格件数',
  defective_qty: '实检不合格件数', ncr_no: '不合格单号', disposition: '批次处置决定', note: '记录',
  root_cause: '根本原因', corrective_action: '整改措施', effective: '验证结论',
}

function node(tag, text) {
  const element = document.createElement(tag)
  if (text != null) element.textContent = String(text)
  return element
}

function options(entries) {
  const select = node('select')
  for (const [value, label] of Object.entries(entries)) select.append(new Option(label, value))
  return select
}

function field(form, key, control, label = fields[key]) {
  const wrapper = node('label', label)
  Object.assign(control, { name: key, required: true })
  wrapper.append(control)
  form.append(wrapper)
  return control
}

function integer(min, max = 1_000_000_000) {
  const input = node('input')
  Object.assign(input, { type: 'number', min, step: 1 })
  if (max != null) input.max = max
  return input
}

function textField(tag, maxLength) {
  return Object.assign(node(tag), { maxLength })
}

// Local desktop deployments can use LAN HTTP, where randomUUID is unavailable.
function requestId() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

function display(key, value) {
  if (key === 'stage') return stages[value] || value
  if (key === 'disposition') return dispositions[value] || value
  if (key === 'effective') return value ? '有效' : '无效，退回整改'
  return value
}

export function mount(root, sdk) {
  let active = true
  let listSequence = 0
  let viewSequence = 0
  let canEdit = false
  let page = 1
  let query = ''
  const perPage = 30
  const style = node('link')
  Object.assign(style, { rel: 'stylesheet', href: new URL('./index.css', import.meta.url).href })
  document.head.append(style)
  const workspace = node('section')
  workspace.className = 'qms-workspace'
  const header = node('header')
  const notices = node('p')
  notices.setAttribute('role', 'status')
  const editor = node('section')
  editor.className = 'qms-detail'
  const list = node('section')
  const filters = node('form')
  filters.className = 'qms-tools'
  const search = textField('input', 200)
  Object.assign(search, { type: 'search', placeholder: '批次、产品或不合格单号' })
  search.setAttribute('aria-label', search.placeholder)
  const statusFilter = options({ '': '全部状态', ...states })
  statusFilter.setAttribute('aria-label', '检验单状态')
  filters.append(search, statusFilter, node('button', '查询'))
  const add = button('新建检验单', newInspection)
  add.className = 'qms-primary'
  add.hidden = true
  header.append(node('h1', 'QMS 质量管理'), add)
  workspace.append(header, filters, notices, editor, list)
  root.replaceChildren(workspace)

  function run(fn) {
    notices.textContent = ''
    Promise.resolve().then(fn).catch(error => {
      if (active && !sdk.signal.aborted) notices.textContent = error.message
    })
  }

  function button(title, onClick) {
    const item = node('button', title)
    item.type = 'button'
    item.onclick = () => run(onClick)
    return item
  }

  async function request(path, values) {
    const response = await sdk.request(path, values && {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(values),
    })
    if (response.status >= 500) throw Error('服务暂时无法确认结果，请重新查询检验单。')
    const data = await response.json()
    if (!response.ok) {
      if (response.status === 409) throw Error('记录已变更或请求发生冲突。请从列表重新打开检验单，核对最新记录。')
      const issue = Array.isArray(data.detail) && data.detail[0]
      if (issue) throw Error('请检查' + (fields[issue.loc?.at(-1)] || '表单内容') + '。')
      throw Error(typeof data.detail === 'string' ? data.detail : '操作失败，请核对输入与账号权限。')
    }
    return data
  }

  async function refresh() {
    const seq = ++listSequence
    const params = new URLSearchParams({ page, per_page: perPage })
    if (query) params.set('q', query)
    if (statusFilter.value) params.set('status', statusFilter.value)
    const result = await request('/inspections?' + params.toString().replaceAll('..', '%2E%2E'))
    if (!active || seq !== listSequence) return
    canEdit = result.can_edit
    add.hidden = !canEdit
    const maxPage = Math.max(1, Math.ceil(result.total / perPage))
    if (page > maxPage) { page = maxPage; return refresh() }
    const heading = node('h2', '检验台账（' + result.total + '）')
    list.replaceChildren(heading)
    if (!result.data.length) { list.append(node('p', '当前条件下没有检验单。')); return }
    const scroll = node('div')
    scroll.className = 'qms-scroll'
    const table = node('table')
    const columns = table.createTHead().insertRow()
    for (const title of ['批次号', '产品或物料', '检验阶段', '进度', '抽样数', '不合格件数', '不合格单号']) columns.append(node('th', title))
    const body = table.createTBody()
    for (const row of result.data) {
      const tr = body.insertRow()
      tr.insertCell().append(button(row.batch_no, () => open(row.id)))
      for (const value of [row.product, stages[row.stage], states[row.status], row.sample_size, row.defective_qty, row.ncr_no]) {
        tr.insertCell().textContent = String(value ?? '—')
      }
    }
    scroll.append(table)
    list.append(scroll)
    if (maxPage > 1) {
      const nav = node('nav')
      const prev = button('上一页', () => { page--; return refresh() })
      const next = button('下一页', () => { page++; return refresh() })
      prev.disabled = page <= 1
      next.disabled = page >= maxPage
      nav.append(prev, node('span', page + ' / ' + maxPage), next)
      list.append(nav)
    }
  }

  function show(title, ...items) {
    const bar = node('header')
    bar.append(node('h2', title), button('收起', () => { viewSequence++; editor.replaceChildren() }))
    editor.replaceChildren(bar, ...items)
  }

  async function open(id) {
    const seq = ++viewSequence
    const row = await request('/inspections/' + id)
    if (active && seq === viewSequence) render(row)
  }

  function bindForm(form, path, payload, title) {
    const seq = viewSequence
    const id = requestId()
    const save = node('button', title)
    save.className = 'qms-primary'
    form.append(save)
    form.onsubmit = event => {
      event.preventDefault()
      if (save.disabled || !canEdit || seq !== viewSequence || !form.reportValidity()) return
      save.disabled = true
      run(async () => {
        try {
          const row = await request(path, { request_id: id, ...payload() })
          if (!active) return
          if (seq === viewSequence) {
            render(row)
            notices.textContent = '已保存。当前状态：' + states[row.status]
          }
          await refresh()
        } finally { save.disabled = false }
      })
    }
  }

  function newInspection() {
    if (!canEdit) return
    viewSequence++
    const form = node('form')
    const stage = field(form, 'stage', options(stages))
    const batch = field(form, 'batch_no', textField('input', 200))
    const product = field(form, 'product', textField('input', 200))
    const standard = field(form, 'standard', textField('textarea', 2000))
    const lot = field(form, 'lot_size', integer(1))
    const sample = field(form, 'sample_size', integer(1))
    const limit = field(form, 'accept_limit', integer(0))
    limit.value = '0'
    lot.oninput = () => { sample.max = lot.value }
    sample.oninput = () => { limit.max = sample.value }
    bindForm(form, '/inspections', () => ({
      stage: stage.value, batch_no: batch.value.trim(), product: product.value.trim(), standard: standard.value.trim(),
      lot_size: Number(lot.value), sample_size: Number(sample.value), accept_limit: Number(limit.value),
    }), '保存检验单')
    show('新建检验单', form)
  }

  function actionForm(row) {
    const [action, title] = nextActions[row.status]
    const form = node('form')
    form.append(node('h3', title))
    if (action === 'inspect') field(form, 'defective_qty', integer(0, row.sample_size))
    if (action === 'correct') {
      field(form, 'root_cause', textField('textarea', 2000))
      field(form, 'corrective_action', textField('textarea', 2000))
    } else {
      if (action === 'verify') {
        const effective = field(form, 'effective', options({ '': '请选择', yes: '有效，关闭不合格单', no: '无效，退回整改' }))
        const disposition = field(form, 'disposition', options({ '': '请选择', ...dispositions }))
        function updateDisposition() {
          disposition.disabled = effective.value !== 'yes'
          disposition.parentElement.hidden = disposition.disabled
          if (disposition.disabled) disposition.value = ''
        }
        effective.onchange = updateDisposition
        updateDisposition()
      }
      field(form, 'note', textField('textarea', 2000), { inspect: '检验发现', contain: '遏制措施及处置范围', verify: '验证证据' }[action])
    }
    bindForm(form, '/inspections/' + row.id + '/actions', () => {
      const data = Object.fromEntries(new FormData(form))
      if (action === 'inspect') data.defective_qty = Number(data.defective_qty)
      if (action === 'verify') data.effective = data.effective === 'yes'
      return { ...data, expected_version: row.version, action }
    }, title)
    return form
  }

  function render(row) {
    viewSequence++
    const summary = node('dl')
    summary.className = 'qms-summary'
    for (const key of ['product', 'stage', 'standard', 'lot_size', 'sample_size', 'accept_limit', 'defective_qty', 'ncr_no', 'disposition']) {
      const term = node('div')
      term.append(node('dt', fields[key]), node('dd', display(key, row[key]) ?? '—'))
      summary.append(term)
    }
    show(row.batch_no + ' · ' + states[row.status], summary)
    if (canEdit && nextActions[row.status]) editor.append(actionForm(row))
    editor.append(node('h3', '追溯记录'))
    const history = node('ol')
    for (const event of row.history || []) {
      const item = node('li')
      const at = new Date(event.at).toLocaleString('zh-CN', { hour12: false })
      item.append(node('strong', eventNames[event.action] || states[event.status]), node('small', at + ' · ' + event.actor_name))
      for (const [key, value] of Object.entries(event.details || {})) {
        if (fields[key] && value != null) item.append(node('p', fields[key] + '：' + display(key, value)))
      }
      history.append(item)
    }
    editor.append(history)
  }

  function searchList() {
    query = search.value.trim()
    page = 1
    viewSequence++
    editor.replaceChildren()
    run(refresh)
  }
  filters.onsubmit = event => { event.preventDefault(); searchList() }
  statusFilter.onchange = searchList
  run(refresh)
  return () => { active = false; style.remove(); root.replaceChildren() }
}
