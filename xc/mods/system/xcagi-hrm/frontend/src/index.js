import './workspace.css'

const states = { active: '在职', departed: '已离职' }
const actions = { onboard: '入职', transfer: '调岗', offboard: '离职' }
const pageSize = 30

function el(tag, text, className) {
  const element = document.createElement(tag)
  if (text != null) element.textContent = String(text)
  if (className) element.className = className
  return element
}

function button(text, onClick, className) {
  const element = el('button', text, className)
  element.type = 'button'
  element.onclick = onClick
  return element
}

function group(tag, className, ...children) {
  const element = el(tag, null, className)
  element.append(...children)
  return element
}

function table(headers, rows) {
  const head = group('tr', '', ...headers.map(title => el('th', title)))
  const body = el('tbody')
  for (const cells of rows) {
    const tr = el('tr')
    for (const value of cells) tr.append(group('td', '', value || '—'))
    body.append(tr)
  }
  return group('div', 'hrm-table', group('table', '', group('thead', '', head), body))
}

function labelledInput(container, name, value, multiline = false) {
  const input = el(multiline ? 'textarea' : 'input')
  input.required = true
  input.maxLength = multiline ? 500 : 100
  input.value = value || ''
  container.append(group('label', '', name, input))
  return input
}

function notice(target, message, error = false) {
  target.setAttribute('role', error ? 'alert' : 'status')
  target.textContent = message
}

export function mount(root, sdk) {
  const style = el('link')
  style.rel = 'stylesheet'
  style.href = new URL('./index.css', import.meta.url).href
  document.head.append(style)
  const title = el('h1', '人力资源管理')
  const add = button('登记入职', () => edit('onboard'), 'hrm-primary')
  add.hidden = true
  const summary = el('dl', null, 'hrm-metrics')
  const summaryNotice = el('p', '', 'hrm-feedback')
  const departments = el('details')
  departments.append(el('summary', '查看部门人数'))
  const departmentList = el('div')
  departments.append(departmentList)

  const query = el('input')
  query.type = 'search'
  query.maxLength = 200
  query.placeholder = '姓名、工号、部门或岗位'
  query.setAttribute('aria-label', '搜索员工')
  const status = el('select')
  status.setAttribute('aria-label', '在职状态')
  for (const [value, label] of Object.entries({all: '全部状态', ...states})) {
    status.append(new Option(label, value))
  }
  const search = el('button', '查询')
  const filters = group('form', 'hrm-toolbar', query, status, search)
  const list = el('div')
  const listNotice = el('p', '', 'hrm-feedback')
  const master = group('section', '', el('h2', '员工花名册'), filters, listNotice, list)
  const detail = el('section')
  detail.hidden = true
  const feedback = el('p', '', 'hrm-feedback')
  const refresh = button('刷新', () => { closeDetail(); loadDirectory() })
  const view = group('div', 'hrm-workspace',
    group('header', '', title, group('div', 'hrm-controls', refresh, add)),
    summaryNotice, summary, departments, feedback, master, detail)
  root.replaceChildren(view)

  let mounted = true
  let canManage = false
  let listSeq = 0
  let directorySeq = 0
  let detailSeq = 0
  let page = 1
  let searchTerm = ''
  const live = () => mounted && !sdk.signal.aborted

  async function request(path, payload) {
    let response
    try {
      response = await sdk.request(path, payload && {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
      })
    } catch {
      throw new Error(payload ? '未收到提交回执。可保留原表单重试，或刷新花名册核对。' : '连接中断，请刷新重试。')
    }
    const body = await response.json().catch(() => ({}))
    if (!response.ok || body.success !== true || body.data == null) {
      const message = response.status < 500 && typeof body.detail === 'string' ? body.detail : ''
      throw new Error(message || '未能取得有效回执，请刷新核对。')
    }
    return body.data
  }

  function closeDetail() {
    detailSeq++
    detail.hidden = true
    detail.replaceChildren()
  }

  function showDetail(...contents) {
    detail.replaceChildren(...contents)
    detail.hidden = false
    detail.tabIndex = -1
    detail.focus()
  }

  async function loadDirectory() {
    const seq = ++directorySeq
    canManage = false
    add.hidden = true
    summary.replaceChildren()
    departmentList.replaceChildren()
    notice(summaryNotice, '正在读取组织概况…')
    loadList()
    try {
      const [counts, org] = await Promise.all([request('/summary'), request('/departments')])
      if (!live() || seq !== directorySeq) return
      for (const [field, label] of [['active', '在职'], ['departed', '已离职'], ['departments', '部门']]) {
        summary.append(group('div', '', el('dt', label), el('dd', counts[field])))
      }
      departmentList.append(org.items.length
        ? table(['部门', '在职人数'], org.items.map(row => [row.department, String(row.employee_count)]))
        : el('p', '暂无部门记录。'))
      canManage = counts.can_manage === true
      add.hidden = !canManage
      for (const control of detail.querySelectorAll('.hrm-manage')) control.hidden = !canManage
      notice(summaryNotice, '')
    } catch (error) {
      if (live() && seq === directorySeq) notice(summaryNotice, '组织概况读取失败。' + error.message, true)
    }
  }

  async function loadList() {
    const seq = ++listSeq
    notice(listNotice, '正在读取花名册…')
    list.replaceChildren()
    try {
      const params = new URLSearchParams({q: searchTerm, status: status.value, page, page_size: pageSize})
      const result = await request('/employees?' + params)
      if (!live() || seq !== listSeq) return
      if (page > 1 && !result.items.length) {
        page = Math.max(1, Math.ceil(result.total / pageSize))
        if (page < Number(params.get('page'))) { loadList(); return }
      }
      const previous = button('上一页', () => { closeDetail(); page--; loadList() })
      const next = button('下一页', () => { closeDetail(); page++; loadList() })
      previous.disabled = page <= 1
      next.disabled = page * pageSize >= result.total
      const rows = result.items.map(row => [
        button(row.employee_name || '查看档案', () => open(row), 'hrm-link'),
        row.employee_no, row.department, row.position, states[row.status] || row.status,
      ])
      list.append(rows.length ? table(['姓名', '工号', '部门', '岗位', '状态'], rows) : el('p', '没有符合条件的员工。'),
        group('div', 'hrm-pagination hrm-controls', previous, el('span', '第 ' + page + ' 页，共 ' + result.total + ' 人'), next))
      notice(listNotice, '')
    } catch (error) {
      if (live() && seq === listSeq) notice(listNotice, '花名册读取失败。' + error.message, true)
    }
  }

  async function open(row) {
    const seq = ++detailSeq
    const line = [row.employee_no, row.department, row.position, states[row.status]].filter(Boolean).join(' · ')
    const history = el('div')
    notice(history, '正在读取记录…')
    const controls = group('div', 'hrm-controls', button('关闭', closeDetail))
    if (row.status === 'active') {
      for (const action of ['offboard', 'transfer']) {
        const change = button('登记' + actions[action], () => edit(action, row), 'hrm-manage')
        change.hidden = !canManage
        controls.prepend(change)
      }
    }
    showDetail(group('header', '', el('h2', row.employee_name), controls), el('p', line), el('h3', '人事变动记录'), history)
    try {
      const result = await request('/employees/' + row.id + '/history')
      if (!live() || seq !== detailSeq) return
      history.replaceChildren()
      const timeline = el('ol')
      for (const record of result.items) {
        const at = new Date(record.occurred_at)
        const when = Number.isNaN(at.getTime()) ? record.occurred_at : at.toLocaleString()
        const assignment = [record.department, record.position].filter(Boolean).join(' / ')
        const prior = record.action === 'transfer' && record.before
        const movement = prior ? [prior.department, prior.position].filter(Boolean).join(' / ') + ' → ' + assignment : assignment
        timeline.append(group('li', '',
          el('strong', (actions[record.action] || record.action) + ' · ' + when),
          el('p', [movement, record.reason, record.actor].filter(Boolean).join(' · '))))
      }
      history.append(result.items.length ? timeline : el('p', '暂无已登记的人事变动。'))
    } catch (error) {
      if (live() && seq === detailSeq) notice(history, '历史记录读取失败。' + error.message, true)
    }
  }

  function edit(action, row) {
    if (!canManage) return
    const seq = ++detailSeq
    const form = el('form')
    const fields = el('fieldset')
    const grid = el('div', null, 'hrm-grid')
    const controls = {}
    if (action === 'onboard') {
      controls.employee_name = labelledInput(grid, '姓名')
      controls.employee_no = labelledInput(grid, '工号')
    }
    if (action !== 'offboard') {
      controls.department = labelledInput(grid, action === 'transfer' ? '新部门' : '部门', row?.department)
      controls.position = labelledInput(grid, action === 'transfer' ? '新岗位' : '岗位', row?.position)
    }
    controls.reason = labelledInput(grid, '登记事由', '', true)
    const confirmed = el('input')
    confirmed.type = 'checkbox'
    confirmed.required = true
    const consent = group('label', 'hrm-confirm', confirmed, '我已核对并确认这项' + actions[action] + '决定')
    const cancel = button('取消', () => row ? open(row) : closeDetail())
    const save = el('button', '保存' + actions[action] + '记录', 'hrm-primary')
    const message = el('p', '', 'hrm-feedback')
    fields.append(grid, consent, group('div', 'hrm-controls', save, cancel))
    form.append(fields, message)
    const heading = '登记' + actions[action] + (row ? ' · ' + row.employee_name + '（' + row.employee_no + '）' : '')
    showDetail(el('h2', heading), form)
    let submitting = false
    let lastBody = ''
    let requestId = ''
    form.onsubmit = async event => {
      event.preventDefault()
      if (submitting || !form.reportValidity() || !canManage) return
      const payload = Object.fromEntries(Object.entries(controls).map(([key, input]) => [key, input.value.trim()]))
      if (Object.values(payload).some(value => !value)) { notice(message, '请填写完整资料。', true); return }
      if (row) payload.revision = row.revision
      payload.confirmed = confirmed.checked
      const body = JSON.stringify(payload)
      if (body !== lastBody) { requestId = crypto.randomUUID(); lastBody = body }
      submitting = true
      fields.disabled = true
      notice(message, '正在提交…')
      try {
        await request(row ? '/employees/' + row.id + '/' + action : '/employees', {...payload, request_id: requestId})
        if (!live()) return
        notice(feedback, heading + '已保存。')
        if (seq === detailSeq) closeDetail()
        loadDirectory()
      } catch (error) {
        if (live() && seq === detailSeq) notice(message, error.message, true)
      } finally { fields.disabled = false; submitting = false }
    }
  }

  function applyFilters() {
    closeDetail()
    page = 1
    searchTerm = query.value.trim()
    loadList()
  }
  filters.onsubmit = event => { event.preventDefault(); applyFilters() }
  status.onchange = applyFilters
  loadDirectory()
  return () => { mounted = false; style.remove(); root.replaceChildren() }
}
