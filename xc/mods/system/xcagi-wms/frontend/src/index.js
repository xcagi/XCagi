import './workspace.css'
import { mountCounts } from './counts.js'

const statuses = { assigned: '待报工', reported: '待交接', exception: '待处理差异', closed: '已结单', cancelled: '已取消' }
const kinds = { putaway: '入库上架', pick: '出库拣货' }
const actions = {
  dispatch: '派工', report: '登记实作数量', close: '复核交接',
  rework: '退回重做', accept_shortage: '接受差异并交接', cancel: '取消派工', reissue: '重新派工',
}
const pageSize = 20

function el(tag, text) {
  const element = document.createElement(tag)
  if (text != null) element.textContent = String(text)
  return element
}

function button(text, onClick) {
  const element = el('button', text)
  element.type = 'button'
  element.onclick = onClick
  return element
}

function field(parent, label, control) {
  const wrapper = el('label', label)
  control.setAttribute('aria-label', label)
  wrapper.append(control)
  parent.append(wrapper)
  return control
}

function input(parent, label, maxLength = 200) {
  const control = el('input')
  control.maxLength = maxLength
  control.required = true
  return field(parent, label, control)
}

function select(parent, label, choices) {
  const control = el('select')
  for (const [value, text] of choices) control.append(new Option(text, value))
  return field(parent, label, control)
}

function table(headers, rows) {
  const element = el('table')
  const head = element.createTHead().insertRow()
  for (const label of headers) {
    const cell = el('th', label)
    cell.scope = 'col'
    head.append(cell)
  }
  const body = element.createTBody()
  for (const cells of rows) {
    const tr = body.insertRow()
    for (const value of cells) tr.insertCell().append(value ?? '—')
  }
  const scroll = el('div')
  scroll.className = 'wms-scroll'
  scroll.append(element)
  return scroll
}

function description(source) {
  return [kinds[source.kind], source.product_name || '商品 #' + source.product_id,
    source.warehouse_name || '仓库 #' + source.warehouse_id,
    source.location_name || source.location_code || (source.location_id && '库位 #' + source.location_id),
    source.batch_no && '批次 ' + source.batch_no].filter(Boolean).join(' · ')
}

// Match the four-decimal ERP ledger without rounding through binary floats.
function quantityTicks(value) {
  const match = /^(\d{1,14})(?:\.(\d{1,4}))?$/.exec(String(value).trim())
  return match ? BigInt(match[1]) * 10000n + BigInt((match[2] || '').padEnd(4, '0')) : null
}

function pagination(result, openPage) {
  const nav = el('nav')
  nav.className = 'wms-pager'
  nav.setAttribute('aria-label', '分页')
  const previous = button('上一页', () => openPage(result.page - 1))
  const next = button('下一页', () => openPage(result.page + 1))
  previous.disabled = result.page <= 1
  next.disabled = result.page * result.per_page >= result.total
  nav.append(previous, el('span', '第 ' + result.page + ' 页 · 共 ' + result.total + ' 条'), next)
  return nav
}

export function mount(root, sdk) {
  const style = el('link')
  style.rel = 'stylesheet'
  style.href = new URL('./index.css', import.meta.url).href
  document.head.append(style)
  const shell = el('section')
  shell.className = 'xc-wms'
  const navigation = el('nav')
  navigation.className = 'wms-tools'
  navigation.setAttribute('aria-label', '仓储工作区')
  const content = el('div')
  let cleanup = () => {}
  let selected = null
  function show(next) {
    if (sdk.signal.aborted || selected === next) return
    cleanup()
    selected = next
    for (const item of navigation.children) item.setAttribute('aria-pressed', String(item === next))
    content.replaceChildren()
    cleanup = next === tasks ? mountTasks(content, sdk) : mountCounts(content, sdk)
  }
  const tasks = button('仓储作业', () => show(tasks))
  const counts = button('库位与盘点', () => show(counts))
  navigation.append(tasks, counts)
  shell.append(el('h1', 'WMS 仓储管理'), navigation, content)
  root.replaceChildren(shell)
  function unmount() {
    cleanup()
    style.remove()
    shell.remove()
    sdk.signal.removeEventListener('abort', unmount)
  }
  sdk.signal.addEventListener('abort', unmount, { once: true })
  if (sdk.signal.aborted) unmount()
  else show(tasks)
  return unmount
}

function mountTasks(root, sdk) {
  const page = el('section')
  const title = el('h2', '仓储作业')
  const feedback = el('p')
  feedback.setAttribute('role', 'status')
  const tools = el('div')
  tools.className = 'wms-tools'
  const filter = select(tools, '作业状态', [['', '全部状态'], ...Object.entries(statuses)])
  const waveFilter = field(tools, '波次', el('input'))
  waveFilter.placeholder = '完整波次号'
  waveFilter.maxLength = 200
  const apply = button('查询作业', () => run(() => loadList(1)))
  const add = button('从 ERP 流水派工', () => run(() => sources(1)))
  add.hidden = true
  tools.append(apply, add)
  const list = el('section')
  list.setAttribute('aria-label', '仓储作业清单')
  const detail = el('section')
  detail.setAttribute('aria-label', '作业详情')
  page.append(title, tools, feedback, list, detail)
  root.replaceChildren(page)
  let active = true
  let accessRevoked = false
  let editable = false
  let listVersion = 0
  let detailVersion = 0
  let currentPage = 1
  const live = () => active && !accessRevoked && !sdk.signal.aborted

  function dispose() {
    if (!active) return
    active = false
    page.remove()
    sdk.signal.removeEventListener('abort', dispose)
  }
  sdk.signal.addEventListener('abort', dispose, { once: true })

  async function request(path, body) {
    const response = await sdk.request(path, body ? {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    } : {})
    if (!live()) throw new Error('会话已结束')
    if (response.status === 401 || response.status === 403) {
      accessRevoked = true
      page.replaceChildren(el('p', '当前账号无法访问仓储作业，请检查登录与模块权限。'))
      throw new Error('访问受限')
    }
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}))
      const message = response.status < 500 && typeof payload.detail === 'string'
        ? payload.detail : '请求未完成，请核对仓储作业记录后重试。'
      throw new Error(message)
    }
    return response.json()
  }

  function run(work) {
    if (!live()) return
    feedback.textContent = ''
    work().catch(error => {
      if (live()) feedback.textContent = error.message || '暂时无法读取仓储作业。'
    })
  }

  function renderList(result) {
    const rows = result.data.map(row => [
      button('作业 #' + row.id, () => run(() => open(row.id))),
      kinds[row.kind], row.source.product_name || '#' + row.source.product_id,
      row.wave, row.assignee, row.expected_quantity + ' ' + (row.source.unit || ''), statuses[row.status],
    ])
    list.replaceChildren(rows.length ? table(['作业单', '类型', '商品', '波次', '执行人', '计划数量', '状态'], rows)
      : el('p', '当前筛选下没有仓储作业。'), pagination(result, number => run(() => loadList(number))))
  }

  async function loadList(number) {
    const version = ++listVersion
    const params = new URLSearchParams({ page: String(number), per_page: String(pageSize) })
    if (filter.value) params.set('status', filter.value)
    if (waveFilter.value.trim()) params.set('wave', waveFilter.value.trim())
    list.replaceChildren(el('p', '正在读取仓储作业…'))
    let result
    try {
      result = await request('/tasks?' + params)
    } catch (error) {
      if (!live() || version !== listVersion) return
      list.replaceChildren(button('重新读取清单', () => run(() => loadList(number))))
      throw error
    }
    if (!live() || version !== listVersion) return
    const lastPage = Math.max(1, Math.ceil(result.total / pageSize))
    if (number > lastPage) return loadList(lastPage)
    if (editable && !result.can_edit) {
      ++detailVersion
      detail.replaceChildren()
    }
    editable = result.can_edit === true
    currentPage = result.page
    add.hidden = !editable
    renderList(result)
  }

  function beginView(title) {
    const version = ++detailVersion
    detail.replaceChildren(el('h2', title), el('p', '正在读取…'))
    return version
  }

  async function readDetail(path, version, retry) {
    try {
      const row = await request(path)
      return live() && version === detailVersion ? row : null
    } catch (error) {
      if (!live() || version !== detailVersion) return null
      detail.replaceChildren(button('重新读取', () => run(retry)))
      throw error
    }
  }

  async function sources(number) {
    if (!editable) return
    const version = beginView('选择 ERP 已过账流水')
    const params = new URLSearchParams({ page: String(number), per_page: String(pageSize) })
    const result = await readDetail('/sources?' + params, version, () => sources(number))
    if (!result) return
    const rows = result.data.map(source => [
      source.task_id ? button('流水 #' + source.id + ' · 打开作业 #' + source.task_id, () => run(() => open(source.task_id)))
        : button('选择流水 #' + source.id, () => dispatch(source)), description(source), source.quantity + ' ' + (source.unit || ''),
    ])
    detail.replaceChildren(el('h2', '选择 ERP 已过账流水'),
      rows.length ? table(['ERP 流水', '作业来源', '数量'], rows) : el('p', '此页没有可选择的入库或出库流水。'),
      pagination(result, page => run(() => sources(page))))
  }

  function submission(form, label, work) {
    const save = el('button', label)
    save.type = 'submit'
    form.append(save)
    form.onsubmit = event => {
      event.preventDefault()
      if (!live() || !editable || save.disabled || !form.reportValidity()) return
      run(async () => {
        save.disabled = true
        try { await work() } finally { save.disabled = false }
      })
    }
  }

  function dispatch(source) {
    if (!live() || !editable) return
    const version = ++detailVersion
    const form = el('form')
    const wave = input(form, '派工波次')
    const assignee = input(form, '执行人')
    const requestId = crypto.randomUUID()
    submission(form, '确认派工', async () => {
      const row = await request('/tasks', { request_id: requestId, source_id: source.id, wave: wave.value.trim(), assignee: assignee.value.trim() })
      if (!live()) return
      if (version === detailVersion) receipt(row)
      await loadList(1)
    })
    detail.replaceChildren(el('h2', '派工 · ERP 流水 #' + source.id),
      el('p', description(source) + ' · ' + source.quantity + ' ' + (source.unit || '')),
      el('p', '该流水已完成库存过账。此处记录实际作业与交接。'), form,
      button('重选流水', () => run(() => sources(1))))
  }

  async function open(id) {
    const version = beginView('作业 #' + id)
    const row = await readDetail('/tasks/' + id, version, () => open(id))
    if (row) receipt(row)
  }

  function receipt(row) {
    const version = ++detailVersion
    const timeline = el('ol')
    for (const event of row.history) {
      const data = event.params
      const when = new Date(event.at).toLocaleString()
      timeline.append(el('li', [when, event.actor_name, actions[event.action] || event.action,
        data.wave && '波次 ' + data.wave, data.assignee && '执行人 ' + data.assignee,
        data.completed_quantity != null && '实作 ' + data.completed_quantity,
        data.reason, data.handover_ref && '凭证 ' + data.handover_ref].filter(Boolean).join(' · ')))
    }
    const unit = row.source.unit || ''
    const quantities = ['计划 ' + row.expected_quantity + unit]
    if (row.completed_quantity != null) quantities.push('实作 ' + row.completed_quantity + unit, '短少 ' + row.shortage_quantity + unit)
    const reference = row.source.reference_id ? ' · ERP 原单 ' + (row.source.reference_type || '') + ' #' + row.source.reference_id : ''
    detail.replaceChildren(el('h2', '作业 #' + row.id + ' · ' + statuses[row.status]),
      el('p', 'ERP 流水 #' + row.movement_id + ' · ' + description(row.source) + reference),
      el('p', '波次 ' + row.wave + ' · 执行人 ' + row.assignee + ' · ' + quantities.join(' / ')),
      el('h3', '作业记录'), timeline, button('刷新详情', () => run(() => open(row.id))))
    if (!editable) return
    const available = {
      assigned: ['report', ...(row.can_cancel ? ['cancel'] : [])], reported: ['close'],
      exception: ['rework', 'accept_shortage'], cancelled: ['reissue'], closed: [],
    }[row.status]
    if (!available?.length) return
    const form = el('form')
    const action = select(form, '办理操作', available.map(code => [code, actions[code]]))
    const fields = el('div')
    form.append(fields)
    function editor() {
      fields.replaceChildren()
      const code = action.value
      const args = {}
      if (code === 'reissue') {
        args.wave = input(fields, '派工波次')
        args.assignee = input(fields, '执行人')
      }
      if (code === 'report') {
        const amount = input(fields, '实作数量', 19)
        amount.inputMode = 'decimal'
        amount.placeholder = '最多四位小数'
        args.completed_quantity = amount
        const reason = input(fields, '短少原因', 1000)
        args.reason = reason
        const expected = quantityTicks(row.expected_quantity)
        function validate() {
          const actual = quantityTicks(amount.value)
          amount.setCustomValidity(amount.value && (actual == null || expected == null || actual > expected)
            ? '请输入不超过计划数量的非负数，最多四位小数。' : '')
          reason.required = actual != null && expected != null && actual < expected
          reason.parentElement.hidden = !reason.required
        }
        amount.oninput = validate
        validate()
      } else if (code !== 'close') {
        args.reason = input(fields, '处理原因', 1000)
      }
      if (code === 'close' || code === 'accept_shortage') args.handover_ref = input(fields, '交接凭证号')
      return args
    }
    let inputs = editor()
    action.onchange = () => { inputs = editor() }
    submission(form, '提交作业记录', async () => {
      const body = { expected_version: row.version, action: action.value }
      for (const [key, control] of Object.entries(inputs)) {
        if (control.required) body[key] = control.value.trim()
      }
      const updated = await request('/tasks/' + row.id + '/actions', body)
      if (!live()) return
      if (version === detailVersion) receipt(updated)
      await loadList(currentPage)
    })
    detail.append(form)
  }

  filter.onchange = () => run(() => loadList(1))
  if (sdk.signal.aborted) dispose()
  else run(() => loadList(1))
  return dispose
}
