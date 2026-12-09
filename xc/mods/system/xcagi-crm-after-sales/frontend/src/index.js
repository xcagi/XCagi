const states = {open: '待受理', processing: '处理中', resolved: '待回访', closed: '已结单'}
const ratings = {satisfied: '满意', neutral: '一般', dissatisfied: '不满意'}
const actions = {
  open: [['processing', '受理工单']],
  processing: [['resolved', '登记解决结果']],
  resolved: [['closed', '回访结单'], ['processing', '退回处理']],
  closed: [],
}

function node(tag, value) {
  const item = document.createElement(tag)
  if (value != null) item.textContent = String(value)
  return item
}

function options(pairs, blank) {
  const select = node('select')
  if (blank != null) select.append(new Option(blank, ''))
  for (const [value, text] of pairs) select.append(new Option(text, value))
  return select
}

function field(form, label, input, maxLength) {
  const group = node('label', label + ' ')
  if (maxLength) input.maxLength = maxLength
  group.append(input)
  form.append(group, node('br'))
  return input
}

export async function mount(root, sdk) {
  let active = true
  let page = 1
  let listSequence = 0
  let viewSequence = 0
  let canEdit = false
  const title = node('h1', '售后工单')
  const toolbar = node('div')
  const filter = options(Object.entries(states), '全部状态')
  filter.setAttribute('aria-label', '筛选工单状态')
  const add = node('button', '登记工单')
  const list = node('div')
  const detail = node('section')
  const feedback = node('p')
  feedback.setAttribute('role', 'status')
  toolbar.append(filter, add)
  root.replaceChildren(title, toolbar, feedback, list, detail)

  async function request(path, body) {
    const response = await sdk.request(path, body ? {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    } : {})
    const payload = await response.json()
    if (!response.ok) throw Error(typeof payload.detail === 'string' ? payload.detail : '请求未完成，请核对输入并重试。')
    return payload
  }

  function run(work) {
    feedback.textContent = ''
    work().catch((error) => {
      if (active && !sdk.signal.aborted) feedback.textContent = error.message
    })
  }

  async function refresh() {
    const sequence = ++listSequence
    const rows = await request('/tickets?' + new URLSearchParams({
      page: String(page), per_page: '20', ...(filter.value ? {status: filter.value} : {}),
    }))
    if (!active || sequence !== listSequence) return
    canEdit = rows.can_edit
    add.hidden = !canEdit
    const table = node('table')
    const head = node('tr')
    for (const label of ['工单', '客户', '优先级', '状态']) head.append(node('th', label))
    table.append(head)
    for (const row of rows.data) {
      const tr = node('tr')
      const subject = node('button', '#' + row.id + ' ' + row.subject)
      subject.onclick = () => run(() => open(row.id))
      const cell = node('td')
      cell.append(subject)
      tr.append(cell, node('td', row.customer_name), node('td', row.priority === 'urgent' ? '紧急' : '普通'), node('td', states[row.status]))
      table.append(tr)
    }
    const pages = node('div')
    const prev = node('button', '上一页')
    const next = node('button', '下一页')
    prev.disabled = page <= 1
    next.disabled = page * 20 >= rows.total
    prev.onclick = () => { page--; run(refresh) }
    next.onclick = () => { page++; run(refresh) }
    pages.append(prev, node('span', ' 第 ' + page + ' 页，共 ' + rows.total + ' 项 '), next)
    list.replaceChildren(rows.data.length ? table : node('p', '当前筛选下没有工单。'), pages)
  }

  function renderTicket(row) {
    viewSequence++
    detail.replaceChildren(node('h2', '#' + row.id + ' ' + row.subject),
      node('p', row.customer_name + ' · ' + states[row.status]), node('h3', '处理记录'))
    const timeline = node('ol')
    for (const event of row.history) {
      timeline.append(node('li', [states[event.status], event.note, ratings[event.satisfaction], event.actor_name, new Date(event.at).toLocaleString()].filter(Boolean).join(' · ')))
    }
    detail.append(timeline)
    if (!canEdit || !actions[row.status]?.length) return
    const form = node('form')
    const status = field(form, '下一步', options(actions[row.status]))
    const note = field(form, '处理或回访记录', node('textarea'), 4000)
    const satisfaction = row.status === 'resolved'
      ? field(form, '客户回访评价', options(Object.entries(ratings), '未取得评价')) : null
    note.required = true
    const save = node('button', '保存处理记录')
    form.append(save)
    form.onsubmit = (event) => {
      event.preventDefault()
      run(async () => {
        const sequence = viewSequence
        save.disabled = true
        try {
          const updated = await request('/tickets/' + row.id + '/actions', {expected_version: row.version, status: status.value, note: note.value, satisfaction: satisfaction?.value || null})
          if (active && sequence === viewSequence) renderTicket(updated)
          await refresh()
        } finally { save.disabled = false }
      })
    }
    detail.append(form)
  }

  async function open(id) {
    const sequence = ++viewSequence
    const row = await request('/tickets/' + id)
    if (active && sequence === viewSequence) renderTicket(row)
  }

  function newTicket() {
    const sequence = ++viewSequence
    const form = node('form')
    const search = field(form, '搜索客户', node('input'), 200)
    const searchButton = node('button', '查找客户')
    searchButton.type = 'button'
    form.append(searchButton)
    const customer = field(form, '选择客户', options([], '请选择客户'))
    customer.required = true
    let searchSequence = 0
    async function lookup() {
      const current = ++searchSequence
      const response = await request('/customers?' + new URLSearchParams({q: search.value}))
      if (!active || sequence !== viewSequence || current !== searchSequence) return
      customer.replaceChildren(new Option(response.data.length ? '请选择客户' : '没有匹配的客户', ''))
      for (const row of response.data) customer.append(new Option(row.customer_name + ' (#' + row.id + ')', row.id))
    }
    searchButton.onclick = () => run(lookup)
    const subject = field(form, '问题标题', node('input'), 200)
    const description = field(form, '问题描述', node('textarea'), 4000)
    const priority = field(form, '优先级', options([['normal', '普通'], ['urgent', '紧急']]))
    subject.required = description.required = true
    const save = node('button', '提交工单')
    form.append(save)
    const id = crypto.randomUUID()
    form.onsubmit = (event) => {
      event.preventDefault()
      run(async () => {
        save.disabled = true
        try {
          const row = await request('/tickets', {request_id: id, customer_id: Number(customer.value),
            subject: subject.value, description: description.value, priority: priority.value})
          if (active && sequence === viewSequence) renderTicket(row)
          await refresh()
        } finally { save.disabled = false }
      })
    }
    detail.replaceChildren(node('h2', '登记工单'), form)
    run(lookup)
  }

  add.hidden = true
  add.onclick = newTicket
  filter.onchange = () => { page = 1; run(refresh) }
  run(refresh)
  return () => { active = false; root.replaceChildren() }
}
