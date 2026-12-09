import './workspace.css'

const statuses = {
  planned: '已计划', active: '进行中', closed: '已结项', accepted: '已验收',
  in_progress: '执行中', done: '已完成', submitted: '待核验', verified: '已核验',
}

function el(tag, text) {
  const node = document.createElement(tag)
  if (text !== undefined) node.textContent = text
  return node
}

function button(text, action) {
  const node = el('button', text)
  node.type = 'button'
  node.onclick = action
  return node
}

function input(container, label, name, type = 'text', required = true) {
  const wrapper = el('label', label)
  const control = el('input')
  Object.assign(control, { name, type, required })
  wrapper.append(control)
  container.append(wrapper)
  return control
}

export function mount(root, sdk) {
  const css = el('link')
  css.rel = 'stylesheet'
  css.href = new URL('./index.css', import.meta.url).href
  document.head.append(css)

  const section = el('section')
  section.className = 'xcagi-pms'
  const navigation = el('nav')
  navigation.setAttribute('aria-label', '项目业务')
  const message = el('p')
  message.setAttribute('role', 'status')
  const controls = el('fieldset')
  controls.setAttribute('aria-label', '项目管理工作台')
  const page = el('div')
  controls.append(navigation, page)
  section.append(el('h1', 'PMS 项目管理'), message, controls)
  root.replaceChildren(section)

  let contract
  let entity
  let parentCode = ''
  let progressCode = null
  let rows = []
  let next = null
  let busy = false
  let active = true
  const current = () => active && !sdk.signal.aborted

  async function request(path, init = {}) {
    const response = await sdk.request('/workspace' + path, init)
    if (!response.ok) {
      const error = await response.json().catch(() => ({}))
      throw new Error(typeof error.detail === 'string' ? error.detail : '请求失败，请核对输入和权限。')
    }
    return response.json()
  }

  async function run(action) {
    if (busy || !current()) return
    busy = true
    controls.disabled = true
    message.textContent = '正在处理…'
    try {
      const notice = await action()
      if (current()) message.textContent = notice || ''
    } catch (error) {
      if (current()) message.textContent = error.message || '操作失败，请重试。'
    } finally {
      busy = false
      if (current()) controls.disabled = false
    }
  }

  const reference = () => entity.fields.find(field => field.type === 'reference')
  const parentEntity = () => contract.entities.find(item => item.id === reference()?.target)

  function openEditor(record) {
    const form = formForRecords(record)
    page.querySelector('.pms-editor').replaceWith(form)
    form.querySelector('input:not([readonly])')?.focus()
  }

  function formForRecords(record) {
    const form = el('form')
    form.className = 'pms-editor'
    form.append(el('h3', record ? '编辑计划 · ' + record.code : '登记' + entity.label))
    const code = input(form, '业务编号', 'code')
    code.value = record?.code ?? ''
    code.readOnly = Boolean(record)
    code.maxLength = 64
    code.pattern = '[A-Za-z0-9_\\-]+'
    const values = new Map()
    for (const field of entity.fields) {
      const control = input(form, field.label, field.key, field.type === 'date' ? 'date' : 'text')
      if (field.type === 'reference') {
        control.placeholder = '请输入' + parentEntity().label + '编号'
        control.value = parentCode
      }
      if (record) {
        control.value = record.data[field.key]
        control.readOnly = !entity.editable_plan_fields.includes(field.key)
      }
      values.set(field.key, control)
    }
    form.append(el('button', record ? '保存计划修改' : '保存' + entity.label))
    if (record) form.append(button('取消修改', () => openEditor()))
    form.onsubmit = event => {
      event.preventDefault()
      if (!form.reportValidity()) return
      void run(async () => {
        const data = Object.fromEntries(Array.from(values, ([key, control]) => [key, control.value.trim()]))
        let path = '/' + entity.id
        let payload = { code: code.value.trim(), data }
        if (record) {
          const changed = entity.editable_plan_fields.filter(key => data[key] !== record.data[key])
          if (!changed.length) return '计划内容没有改动。'
          path += '/' + encodeURIComponent(record.code) + '/plan'
          payload = { revision: record.revision, changes: Object.fromEntries(changed.map(key => [key, data[key]])) }
        }
        const saved = await request(path, {
          method: record ? 'PATCH' : 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        })
        if (!current()) return
        form.replaceWith(formForRecords())
        await list()
        return '已保存 ' + saved.code
      })
    }
    return form
  }

  async function advance(row) {
    await request('/' + entity.id + '/' + encodeURIComponent(row.code) + '/advance', {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ revision: row.revision }),
    })
    if (current()) await list()
    return '已更新 ' + row.code
  }

  async function showProgress(code) {
    progressCode = code
    const panel = page.querySelector('.pms-progress')
    panel.replaceChildren(el('h3', code + ' · 项目进度'), button('刷新进度', () => run(() => showProgress(code))))
    const progress = await request('/projects/' + encodeURIComponent(code) + '/progress')
    if (!current()) return
    const table = el('table')
    const caption = table.createCaption()
    caption.textContent = '统计日期 ' + progress.as_of
    const header = table.createTHead().insertRow()
    for (const label of ['项目内容', '总数', '已完成', '逾期未完成']) {
      const th = el('th', label)
      th.scope = 'col'
      header.append(th)
    }
    const body = table.createTBody()
    for (const [kind, label] of [['milestones', '里程碑'], ['tasks', '任务']]) {
      const counts = progress[kind]
      const row = body.insertRow()
      for (const value of [label, counts.total, counts.completed, counts.overdue]) row.insertCell().textContent = value
    }
    panel.append(table)
    if (!progress.milestones.total && !progress.tasks.total) panel.append(el('p', '项目尚未登记里程碑或任务。'))
  }

  function planHistory(record) {
    const history = el('details')
    const entries = el('div')
    history.append(el('summary', '计划变更记录'), entries)
    async function load(after = 0) {
      const path = '/' + entity.id + '/' + encodeURIComponent(record.code) + '/plan-history?after=' + after
      const data = await request(path)
      if (!current()) return
      entries.querySelector('button')?.remove()
      if (!after) entries.replaceChildren()
      if (!data.changes.length && !after) entries.append(el('p', '暂无计划变更。'))
      for (const change of data.changes) {
        entries.append(el('p', '版本 ' + change.revision + ' · 经办人 ' + change.changed_by + ' · ' + change.changed_at))
        for (const field of entity.fields.filter(field => Object.hasOwn(change.after, field.key))) {
          entries.append(el('p', field.label + '：' + change.before[field.key] + ' → ' + change.after[field.key]))
        }
      }
      if (data.next_after != null) entries.append(button('加载更多变更', () => run(() => load(data.next_after))))
    }
    history.ontoggle = () => {
      if (history.open && !busy) void run(() => load())
    }
    return history
  }

  function renderRecords(target) {
    const child = contract.entities.find(item => item.fields.some(field => field.target === entity.id))
    const table = el('table')
    const header = table.createTHead().insertRow()
    const columns = ['编号', ...entity.fields.map(field => field.label), '状态']
    if (entity.id === 'acceptances') columns.push('核验人', '核验时间（UTC）')
    for (const title of [...columns, '操作']) {
      const th = el('th', title)
      th.scope = 'col'
      header.append(th)
    }
    const body = table.createTBody()
    for (const record of rows) {
      const row = body.insertRow()
      for (const value of [record.code, ...entity.fields.map(field => record.data[field.key]), statuses[record.status] ?? record.status]) {
        row.insertCell().textContent = value
      }
      if (entity.id === 'acceptances') {
        row.insertCell().textContent = record.verification?.verified_by ?? '待核验'
        row.insertCell().textContent = record.verification?.verified_at ?? '—'
      }
      const actions = row.insertCell()
      const nextStage = entity.statuses[record.stage + 1]
      if (contract.can_edit === true && nextStage) {
        if (entity.editable_plan_fields?.length) actions.append(button('编辑计划', () => openEditor(record)))
        actions.append(button('转为' + (statuses[nextStage] ?? nextStage), () => run(() => advance(record))))
      }
      if (entity.editable_plan_fields?.length) actions.append(planHistory(record))
      if (entity.id === 'projects') actions.append(button('查看进度', () => run(() => showProgress(record.code))))
      if (child) actions.append(button('查看' + child.label, () => run(() => select(child, record.code))))
    }
    target.replaceChildren(rows.length ? table : el('p', '暂无符合条件的记录。'))
    if (next) target.append(button('加载更多', () => run(() => list(true))))
  }

  async function list(more = false) {
    const params = new URLSearchParams()
    if (parentCode && reference()) {
      params.set('ref_field', reference().key)
      params.set('ref_code', parentCode)
    }
    if (more && next) params.set('after', next)
    const data = await request('/' + entity.id + (params.size ? '?' + params : ''))
    if (!current()) return
    rows = more ? [...rows, ...data.records] : data.records
    next = data.next_after
    renderRecords(page.querySelector('.pms-records'))
    if (!more && progressCode) await showProgress(progressCode)
  }

  async function select(target, filter = '') {
    entity = target
    parentCode = filter
    progressCode = null
    rows = []
    next = null
    navigation.replaceChildren()
    for (const item of contract.entities) {
      const tab = button(item.label, () => run(() => select(item)))
      tab.setAttribute('aria-pressed', String(entity.id === item.id))
      navigation.append(tab)
    }
    page.replaceChildren(el('h2', entity.label))
    if (contract.can_edit === true) page.append(formForRecords())
    const filterForm = el('form')
    if (reference()) {
      const filterInput = input(filterForm, '按' + parentEntity().label + '编号筛选', 'filter', 'text', false)
      filterInput.value = parentCode
      filterForm.append(el('button', '筛选'))
      filterForm.onsubmit = event => {
        event.preventDefault()
        void run(() => select(entity, filterInput.value.trim()))
      }
    }
    filterForm.append(button('刷新列表', () => run(() => list())))
    const output = el('div')
    output.className = 'pms-records'
    const progressPanel = el('section')
    progressPanel.className = 'pms-progress'
    progressPanel.setAttribute('aria-label', '所选项目进度')
    page.append(filterForm, progressPanel, output)
    await list()
  }

  async function loadWorkspace() {
    contract = await request('')
    if (current()) await select(contract.entities[0])
  }

  page.append(button('重新读取工作台', () => run(loadWorkspace)))
  void run(loadWorkspace)
  return () => {
    active = false
    css.remove()
    root.replaceChildren()
  }
}
