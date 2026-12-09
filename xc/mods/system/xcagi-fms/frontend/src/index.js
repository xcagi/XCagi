import './workspace.css'

const views = {
  dashboard: '财务总览', receivables: '应收与收款', payables: '采购应付', transactions: '财务凭证',
}
const types = {
  receivable: '应收', payable: '应付', receipt: '收款', payment: '付款',
  revenue: '收入', expense: '费用', adjustment: '调整',
}
const states = {
  pending: '待处理', approved: '已批准', confirmed: '已确认', paid: '已付', partial: '部分支付',
  completed: '已完成', cancelled: '已取消', posted: '已过账', draft: '草稿', received: '已收货',
}
const number = new Intl.NumberFormat('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2})
const money = value => value == null ? '—' : number.format(value)

function el(tag, text) {
  const node = document.createElement(tag)
  if (text != null) node.textContent = String(text)
  return node
}

function button(text, action) {
  const node = el('button', text)
  node.type = 'button'
  node.onclick = action
  return node
}

function table(headers, rows) {
  const grid = el('table')
  const header = grid.createTHead().insertRow()
  for (const name of headers) header.append(el('th', name))
  const body = grid.createTBody()
  for (const row of rows) {
    const tr = body.insertRow()
    for (const value of row) tr.append(el('td', value ?? '—'))
  }
  const scroll = el('div')
  scroll.className = 'fms-scroll'
  scroll.append(grid)
  return scroll
}

function dashboard(data) {
  const box = el('div')
  box.append(el('h2', '经营概况'), table(
    ['出货收入', '采购已付成本', '毛利', '毛利率', '当前未结采购应付（全期）'],
    [[money(data.total_revenue), money(data.total_cost), money(data.gross_profit),
      number.format(data.gross_margin_pct) + '%', money(data.total_payable)]],
  ))
  if (data.total_payable === null) {
    box.append(el('p', '有未结采购单缺少单据金额，应付合计待核对。'))
  }
  box.append(el('h2', '已完成的手工收付款'))
  const rows = Object.entries(data.manual_by_currency).map(([currency, sums]) =>
    [currency, money(sums.receipt), money(sums.payment)])
  box.append(rows.length ? table(['币种', '收款', '付款'], rows) : el('p', '暂无已完成的手工收付款。'))
  return box
}

function records(view, data) {
  if (!data.length) return el('p', '暂无记录。')
  if (view === 'payables') return table(
    ['采购单号', '供应商', '单据金额', '已付', '待付', '订单日期', '状态'],
    data.map(r => [r.order_no, r.supplier_name, money(r.total_amount), money(r.paid_amount),
      money(r.outstanding), r.order_date, states[r.status] || r.status]),
  )
  return table(
    ['编号', '类型', '交易方', '币种', '金额', '发生日期', '到期日', '状态', '摘要'],
    data.map(r => [r.id, types[r.transaction_type] || r.transaction_type, r.counterparty_name, r.currency,
      money(r.amount), r.transaction_date?.slice(0, 10), r.due_date?.slice(0, 10), states[r.status] || r.status, r.description]),
  )
}

function input(type, attributes = {}) {
  return Object.assign(el('input'), {type}, attributes)
}

function select(items) {
  const control = el('select')
  for (const [value, label] of Object.entries(items)) control.add(new Option(label, value))
  return control
}

function requestId() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  // getRandomValues also works when the desktop host is reached through LAN HTTP.
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

export function mount(root, sdk) {
  const style = el('link')
  style.rel = 'stylesheet'
  style.href = new URL('./index.css', import.meta.url).href
  document.head.append(style)
  const workspace = el('section')
  workspace.className = 'fms-workspace'
  const nav = el('nav')
  nav.setAttribute('aria-label', '财务视图')
  const status = el('p')
  status.setAttribute('role', 'status')
  const content = el('section')
  const editor = el('section')
  const periodForm = el('form')
  periodForm.className = 'fms-period'
  periodForm.setAttribute('aria-label', '业务日期筛选')
  function dateField(label) {
    const field = el('label', label)
    const control = input('date')
    field.append(control)
    periodForm.append(field)
    return control
  }
  const start = dateField('业务起始日期')
  const end = dateField('业务截止日期')
  const apply = el('button', '按日期查询')
  apply.type = 'submit'
  const clear = button('清除日期', () => {
    start.value = end.value = ''
    applyPeriod()
  })
  periodForm.append(apply, clear)
  const receipt = el('p')
  receipt.setAttribute('role', 'status')
  const create = button('登记凭证', showEditor)
  create.hidden = true
  const header = el('header')
  header.append(el('h1', 'FMS 财务管理'), create)
  workspace.append(header, nav, periodForm, receipt, editor, status, content)
  root.replaceChildren(workspace)
  let active = true
  let sequence = 0
  let current = 'dashboard'
  let page = 1
  let canCreate = false
  let transactionType = ''
  let startDate = ''
  let endDate = ''
  function applyPeriod() {
    end.setCustomValidity(start.value && end.value && start.value > end.value ? '截止日期必须大于或等于起始日期。' : '')
    if (!periodForm.reportValidity()) return
    startDate = start.value
    endDate = end.value
    page = 1
    refresh()
  }
  end.oninput = start.oninput = () => end.setCustomValidity('')
  periodForm.onsubmit = event => { event.preventDefault(); applyPeriod() }

  function setView(view) {
    current = view
    page = 1
    return refresh()
  }
  for (const [view, name] of Object.entries(views)) {
    const tab = button(name, () => setView(view))
    tab.dataset.view = view
    nav.append(tab)
  }
  async function refresh() {
    const ticket = ++sequence
    for (const tab of nav.querySelectorAll('button')) {
      tab.setAttribute('aria-pressed', String(tab.dataset.view === current))
    }
    status.textContent = '正在读取' + views[current] + '…'
    content.replaceChildren()
    const params = new URLSearchParams()
    if (current !== 'dashboard') {
      params.set('page', String(page))
      params.set('per_page', '20')
    }
    if (startDate) params.set('start_date', startDate)
    if (endDate) params.set('end_date', endDate)
    if (current === 'transactions' && transactionType) params.set('transaction_type', transactionType)
    try {
      const res = await sdk.request('/' + current + (params.size ? '?' + params : ''))
      if (!res.ok) throw Error()
      const result = await res.json()
      if (!active || ticket !== sequence) return
      if (result.success !== true) throw Error()
      if (current === 'dashboard') {
        content.append(dashboard(result.data))
        canCreate = result.permissions?.create === true
        create.hidden = !canCreate || editor.hasChildNodes()
      } else {
        content.append(el('h2', views[current]))
        if (current === 'transactions') {
          const filter = select({'': '全部类型', ...types})
          filter.setAttribute('aria-label', '凭证类型筛选')
          filter.value = transactionType
          filter.onchange = () => { transactionType = filter.value; setView(current) }
          content.append(filter)
        }
        content.append(records(current, result.data))
        const paging = el('footer')
        const previous = button('上一页', () => { page--; refresh() })
        const next = button('下一页', () => { page++; refresh() })
        previous.disabled = page <= 1
        next.disabled = page * result.per_page >= result.total
        paging.append(previous, el('span', '第 ' + page + ' 页，共 ' + result.total + ' 条'), next)
        content.append(paging)
      }
      status.textContent = ''
    } catch {
      if (!active || ticket !== sequence) return
      if (current === 'dashboard') {
        canCreate = false
        create.hidden = true
      }
      status.textContent = '读取失败，请检查连接和财务权限。'
      content.replaceChildren(button('重新读取', refresh))
    }
  }

  function closeEditor() {
    editor.replaceChildren()
    create.hidden = !canCreate
  }
  function showEditor() {
    if (!canCreate || editor.hasChildNodes()) return
    const id = requestId()
    receipt.textContent = ''
    create.hidden = true
    const form = el('form')
    const fields = el('fieldset')
    fields.append(el('legend', '登记手工凭证'))
    function field(label, control) {
      const wrapper = el('label', label)
      control.setAttribute('aria-label', label)
      wrapper.append(control)
      fields.append(wrapper)
      return control
    }
    const type = field('凭证类型', select(types))
    const voucherStatus = field('业务状态', select({pending: '待处理', completed: '已完成'}))
    const amount = field('金额', input('number', {required: true, min: '0.01', max: '9999999999.99', step: '0.01'}))
    const currency = field('币种', input('text', {value: 'CNY', required: true, pattern: '[A-Za-z]{3}', maxLength: 3}))
    const party = field('交易方', input('text', {maxLength: 128}))
    const due = field('到期日', input('date'))
    const description = field('摘要', input('text', {maxLength: 500}))
    const save = el('button', '提交凭证')
    save.type = 'submit'
    fields.append(save, button('取消', closeEditor))
    form.append(fields)
    editor.replaceChildren(form)
    type.focus()
    form.onsubmit = async event => {
      event.preventDefault()
      if (fields.disabled || !form.reportValidity()) return
      fields.disabled = true
      receipt.textContent = '正在提交凭证…'
      const payload = {request_id: id, transaction_type: type.value, status: voucherStatus.value, amount: amount.value, currency: currency.value.toUpperCase()}
      if (party.value.trim()) payload.counterparty_name = party.value.trim()
      if (description.value.trim()) payload.description = description.value.trim()
      if (due.value) payload.due_date = due.value
      try {
        const res = await sdk.request('/transactions', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)})
        const body = await res.json()
        if (!active) return
        const task = body.task_id || body.run_id || body.request_id || id
        if (body.reconciliation_required || body.requires_reconciliation || body.outcome === 'unknown') {
          receipt.textContent = '提交结果待核对。请按标识 ' + task + ' 查询原任务。'
        } else if (body.pending_approval || body.error_code === 'approval_required') {
          const approval = body.approval_request_id ? '审批请求号 ' + body.approval_request_id + '。' : ''
          receipt.textContent = '凭证等待审批，请在宿主「审批中心」查看待办。' + approval + '任务标识 ' + task
        } else if (res.status === 202) {
          receipt.textContent = '请求已受理，等待执行结果。任务标识 ' + task
        } else if (res.status === 200 && body.success === true) {
          receipt.textContent = '已登记凭证。' + (body.data?.id ? '凭证编号 ' + body.data.id : '任务标识 ' + task)
          closeEditor()
          transactionType = ''
          startDate = endDate = start.value = end.value = ''
          end.setCustomValidity('')
          await setView('transactions')
          return
        } else if (res.status === 422 || res.status === 400 && body.execution_status === 'not_started') {
          receipt.textContent = '请求未执行，请检查凭证字段后重新提交。'
          fields.disabled = false
          return
        } else if (res.status === 401 || res.status === 403) {
          receipt.textContent = '当前账号无权登记凭证。'
          canCreate = false
        } else {
          receipt.textContent = '未取得成功回执，请按标识 ' + task + ' 核对原任务。'
        }
      } catch {
        if (!active) return
        receipt.textContent = '连接中断，提交结果待核对。请求标识 ' + id
      }
      closeEditor()
    }
  }
  refresh()
  return () => {
    active = false
    style.remove()
    root.replaceChildren()
  }
}
