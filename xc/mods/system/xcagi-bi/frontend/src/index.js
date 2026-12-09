import './workspace.css'

const states = {unpaid: '未收款', partial: '部分收款', paid: '已收款', refunded: '已退款'}
const pageSize = 25

function el(tag, text, className) {
  const node = document.createElement(tag)
  if (text != null) node.textContent = text
  if (className) node.className = className
  return node
}

function action(text, onClick) {
  const button = el('button', text)
  button.type = 'button'
  button.onclick = onClick
  return button
}

function table(headers, rows) {
  const grid = el('table')
  const headings = grid.createTHead().insertRow()
  for (const label of headers) {
    const th = el('th', label)
    th.scope = 'col'
    headings.append(th)
  }
  const body = grid.createTBody()
  for (const row of rows) {
    const tr = body.insertRow()
    for (const value of row) {
      tr.insertCell().append(value ?? '—')
    }
  }
  const frame = el('div', null, 'bi-scroll')
  frame.append(grid)
  return frame
}

function inputField(form, name, label, type, value) {
  const field = el('label', label)
  const input = el('input')
  Object.assign(input, {type, value, name, required: true})
  field.append(input)
  form.append(field)
  return input
}

function localDate(date) {
  return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'),
    String(date.getDate()).padStart(2, '0')].join('-')
}

class ReportError extends Error {}

async function read(sdk, endpoint, params) {
  const response = await sdk.request(endpoint + '?' + new URLSearchParams(params))
  if (response.ok) return response
  if (response.status === 401) throw new ReportError('登录已过期，请重新登录。')
  if (response.status === 403) throw new ReportError('当前账号无权读取此数据。')
  if (response.status === 422 || response.status === 400) throw new ReportError('请检查日期范围和币种。')
  throw new ReportError('服务暂时无法读取数据，请稍后重试。')
}

function reason(error) {
  return error instanceof ReportError ? error.message : '无法读取数据，请检查连接后重试。'
}

function metric(label, value) {
  const card = el('div', null, 'bi-metric')
  card.append(el('dt', label), el('dd', value))
  return card
}

export function mount(root, sdk) {
  const style = el('link')
  style.rel = 'stylesheet'
  style.href = new URL('./index.css', import.meta.url).href
  document.head.append(style)
  const view = el('section', null, 'xcagi-bi')
  const form = el('form', null, 'bi-filters')
  const today = new Date()
  const start = inputField(form, 'start_date', '确认日期起', 'date', localDate(new Date(today.getFullYear(), today.getMonth(), 1)))
  const end = inputField(form, 'end_date', '确认日期止', 'date', localDate(today))
  const currency = inputField(form, 'currency', '币种', 'text', 'CNY')
  Object.assign(currency, {maxLength: 3, pattern: '[A-Za-z]{3}', title: '三位币种代码，如 CNY、USD'})
  const submit = el('button', '查询')
  submit.type = 'submit'
  form.append(submit)
  const status = el('p')
  status.setAttribute('role', 'status')
  const report = el('div')
  const detail = el('section', null, 'bi-detail')
  detail.setAttribute('aria-live', 'polite')
  view.append(el('h1', 'BI 商业智能分析'), form, status, report, detail)
  root.replaceChildren(view)
  let reportId = 0
  let detailId = 0
  const current = id => !sdk.signal.aborted && id === reportId

  async function loadOrders(filters, title, version, page = 1) {
    const run = ++detailId
    const heading = el('h2', title)
    detail.replaceChildren(heading, el('p', '正在读取订单明细…'))
    try {
      const response = await read(sdk, '/orders', {...filters, page, page_size: pageSize})
      const result = await response.json()
      if (!current(version) || run !== detailId) return
      detail.replaceChildren(heading)
      if (!result.total) {
        detail.append(el('p', '此范围内没有订单。'))
        return
      }
      const pages = Math.ceil(result.total / result.page_size)
      const rows = result.items.map(row => [row.order_no, row.date, row.customer_name, states[row.payment_state],
        row.order_amount, row.paid_amount])
      detail.append(table(['订单号', '确认日', '客户', '收款状态', '订单额', '累计已收'], rows))
      const pager = el('div', null, 'bi-actions')
      if (page > 1) pager.append(action('上一页', () => loadOrders(filters, title, version, page - 1)))
      pager.append(el('span', '第 ' + page + ' / ' + pages + ' 页 · 共 ' + result.total + ' 笔'))
      if (page < pages) pager.append(action('下一页', () => loadOrders(filters, title, version, page + 1)))
      detail.append(pager)
    } catch (error) {
      if (current(version) && run === detailId) {
        detail.replaceChildren(heading, el('p', reason(error)), action('重试明细', () => loadOrders(filters, title, version, page)))
      }
    }
  }

  async function download(filters, version, button) {
    button.disabled = true
    status.textContent = '正在生成 CSV…'
    try {
      const response = await read(sdk, '/export', filters)
      const blob = await response.blob()
      if (!current(version)) return
      const url = URL.createObjectURL(blob)
      const link = el('a')
      link.href = url
      link.download = 'bi-' + filters.start_date + '-' + filters.end_date + '-' + filters.currency + '.csv'
      view.append(link)
      try { link.click() } finally {
        link.remove()
        setTimeout(() => URL.revokeObjectURL(url), 1000)
      }
      status.textContent = '已生成汇总 CSV。'
    } catch (error) {
      if (current(version)) status.textContent = reason(error)
    } finally {
      button.disabled = false
    }
  }

  function show(result, version) {
    const {start_date, end_date, currency, kpis} = result
    const filters = {start_date, end_date, currency}
    const overview = el('div', null, 'bi-heading')
    overview.append(el('h2', '订单经营概览'), el('span', start_date + ' 至 ' + end_date + ' · ' + currency))
    const actions = el('div', null, 'bi-actions')
    if (result.can_drilldown && kpis.order_count > 0) {
      actions.append(action('查看全部订单', () => loadOrders(filters, '全部订单 · ' + currency, version)))
    }
    if (result.can_export) {
      const button = action('导出汇总 CSV', () => download(filters, version, button))
      actions.append(button)
    }
    const cards = el('dl', null, 'bi-metrics')
    cards.append(metric('订单数', kpis.order_count), metric('订单额 · ' + currency, kpis.order_amount),
      metric('累计已收 · ' + currency, kpis.paid_amount))
    report.append(overview, cards, el('p', '按订单确认日统计，排除补货和退货子单。累计已收为所选订单截至查询时的已收金额。', 'bi-note'), actions)
    if (!kpis.order_count) {
      report.append(el('p', '所选日期和币种没有符合条件的订单。'))
      return
    }
    function dimension(label, match, count) {
      return result.can_drilldown && count > 0
        ? action(label, () => loadOrders({...filters, ...match}, label + ' · 订单明细 · ' + currency, version))
        : label
    }
    const groups = el('div', null, 'bi-groups')
    const trend = el('section')
    const maxOrders = Math.max(1, ...result.trend.map(row => row.order_count))
    const days = result.trend.map(row => {
      const count = el('span', String(row.order_count), 'bi-count')
      const meter = el('meter')
      meter.setAttribute('aria-hidden', 'true')
      meter.min = 0
      meter.max = maxOrders
      meter.value = row.order_count
      count.append(meter)
      return [dimension(row.date, {start_date: row.date, end_date: row.date}, row.order_count), count, row.order_amount, row.paid_amount]
    })
    trend.append(el('h3', '每日趋势'), table(['确认日', '订单数', '订单额', '累计已收'], days))
    const breakdown = el('section')
    breakdown.append(el('h3', '收款状态分布'), table(['收款状态', '订单数', '订单额', '累计已收'], result.breakdown.map(row => [
      dimension(states[row.payment_state] ?? row.payment_state, {payment_state: row.payment_state}, row.order_count),
      row.order_count, row.order_amount, row.paid_amount,
    ])))
    groups.append(trend, breakdown)
    report.append(groups)
  }

  async function query() {
    const version = ++reportId
    report.replaceChildren()
    detail.replaceChildren()
    currency.value = currency.value.trim().toUpperCase()
    if (!form.checkValidity() || end.value < start.value || end.valueAsNumber - start.valueAsNumber >= 366 * 86400000) {
      status.textContent = '请选择连续 1 至 366 天，并填写三位币种代码。'
      return
    }
    status.textContent = '正在读取经营数据…'
    try {
      const response = await read(sdk, '/report', {start_date: start.value, end_date: end.value, currency: currency.value})
      const result = await response.json()
      if (!current(version)) return
      status.textContent = ''
      show(result, version)
    } catch (error) {
      if (current(version)) status.textContent = reason(error)
    }
  }
  form.onsubmit = event => { event.preventDefault(); void query() }
  void query()
  return () => { ++reportId; style.remove(); root.replaceChildren() }
}
