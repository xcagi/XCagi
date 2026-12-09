function el(tag, text) {
  const result = document.createElement(tag)
  if (text != null) result.textContent = text
  return result
}

function field(form, label, input) {
  const wrapper = el('label', label + ' ')
  wrapper.append(input)
  form.append(wrapper)
}

export async function mount(root, sdk) {
  let active = true
  let cycle = 0
  let page = 1
  const period = el('input')
  period.type = 'month'
  period.setAttribute('aria-label', '计划月份')
  const today = new Date()
  period.value = today.getFullYear() + '-' + String(today.getMonth() + 1).padStart(2, '0')
  const body = el('section')
  const detail = el('section')
  const status = el('p')
  status.setAttribute('role', 'status')
  root.replaceChildren(el('h1', '销售目标与预测'), period, status, body, detail)

  async function request(path, payload) {
    const response = await sdk.request(path, payload ? {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
    } : {})
    const data = await response.json()
    if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : '操作失败，请核对权限和输入。')
    return data
  }

  function run(fn) {
    status.textContent = ''
    Promise.resolve().then(fn).catch(error => {
      if (active && !sdk.signal.aborted) status.textContent = error.message
    })
  }

  function button(label, fn) {
    const control = el('button', label)
    control.type = 'button'
    control.onclick = () => run(fn)
    return control
  }

  function editor(name, path, current, displayCycle) {
    const form = el('form')
    const amount = el('input')
    Object.assign(amount, {type: 'number', step: '0.01', min: '0', required: true, value: current?.amount || ''})
    const note = el('textarea')
    Object.assign(note, {required: true, maxLength: 1000})
    field(form, '金额（人民币元）', amount)
    field(form, '判断依据或调整说明', note)
    const save = el('button', '保存')
    form.append(save)
    form.onsubmit = event => {
      event.preventDefault()
      if (save.disabled) return
      save.disabled = true
      run(async () => {
        try {
          await request(path, {base_version: current?.version || 0, amount: amount.value, note: note.value})
          if (displayCycle === cycle) await refresh()
        } finally { save.disabled = false }
      })
    }
    detail.replaceChildren(el('h2', name), form)
  }

  function history(base, row, offset = 1) {
    const before = cycle
    return request(base + '/history/' + row.opportunity_id + '?page=' + offset).then(result => {
      if (before !== cycle || !active) return
      const list = el('ol')
      for (const item of result.records) {
        list.append(el('li', 'V' + item.version + ' · ¥' + item.amount + ' · ' + item.note + ' · ' + item.entered_at + ' UTC'))
      }
      detail.replaceChildren(el('h2', row.name + ' · 历史版本'), list)
      if (offset > 1) detail.append(button('上一页版本', () => history(base, row, offset - 1)))
      if (result.records.length === 30) detail.append(button('下一页版本', () => history(base, row, offset + 1)))
    })
  }

  function pickOpportunity(base, displayCycle) {
    const search = el('input')
    search.setAttribute('aria-label', '搜索商机名称')
    search.maxLength = 200
    const choices = el('div')
    let seq = 0
    async function find(p = 1) {
      const id = ++seq
      const result = await request('/opportunities?q=' + encodeURIComponent(search.value) + '&page=' + p)
      if (!active || id !== seq || displayCycle !== cycle) return
      choices.replaceChildren()
      for (const item of result.data) {
        choices.append(button(item.name + '（' + item.id + '）', async () => {
          const previous = await request(base + '/history/' + item.id)
          if (active && displayCycle === cycle) editor(item.name, base + '/opportunities/' + item.id, previous.records[0], displayCycle)
        }))
      }
      if (!result.total) choices.append(el('p', '没有匹配的商机'))
      if (p > 1) choices.append(button('上一页商机', () => find(p - 1)))
      if (p * 30 < result.total) choices.append(button('下一页商机', () => find(p + 1)))
    }
    detail.replaceChildren(el('h2', '选择要填报的商机'), search, button('搜索', () => find()), choices)
    return find()
  }

  async function refresh() {
    const displayCycle = ++cycle
    detail.replaceChildren()
    body.replaceChildren()
    if (!period.value) return
    const base = '/months/' + period.value
    const result = await request(base + '?page=' + page)
    if (!active || displayCycle !== cycle) return
    const target = result.target
    body.append(el('p', '月目标 ' + (target ? '¥' + target.amount : '待登记') + '　填报预测 ¥' + result.forecast +
      (target ? '　目标减预测 ¥' + result.gap : '')))
    if (result.can_edit) body.append(button(target ? '修订月目标' : '登记月目标',
      () => editor('月度销售目标', base + '/target', target, displayCycle)))
    if (target) {
      body.append(button('目标历史', () => history(base, target)))
      if (result.can_edit) body.append(button('填报商机预测', () => pickOpportunity(base, displayCycle)))
    }
    const list = el('ul')
    for (const row of result.records) {
      const line = el('li', row.name + '　¥' + row.amount + '　V' + row.version + '　')
      if (result.can_edit) line.append(button('修订', () => editor(row.name, base + '/opportunities/' + row.opportunity_id, row, displayCycle)))
      line.append(button('历史', () => history(base, row)))
      list.append(line)
    }
    body.append(list)
    if (page > 1) body.append(button('上一页预测', () => { page--; return refresh() }))
    if (page * 30 < result.total) body.append(button('下一页预测', () => { page++; return refresh() }))
  }

  period.onchange = () => { page = 1; run(refresh) }
  run(refresh)
  return () => { active = false; cycle++; root.replaceChildren() }
}
