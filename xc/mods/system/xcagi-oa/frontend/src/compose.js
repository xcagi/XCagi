import { button, el, field, kinds, newKey, option } from './fields'

function configurePanel(kind, request, reload, selectedFlow) {
  const panel = el('details', undefined, 'oa-config')
  panel.append(el('summary', '配置审批流程'))
  const form = el('form')
  const name = field(form, '流程名称', el('input'))
  Object.assign(name, { required: true, maxLength: 128, value: kinds[kind].label + '审批' })
  const reviewer = field(form, '审批人', el('select'))
  reviewer.required = true
  const message = el('p')
  message.setAttribute('role', 'status')
  const save = el('button', '保存流程')
  save.disabled = true
  let loaded = false
  let loading = false
  async function loadReviewers() {
    if (loaded || loading || !panel.open) return
    loading = true
    message.textContent = '正在读取审批人…'
    try {
      const { data } = await request('/reviewers')
      reviewer.replaceChildren(option('', '请选择审批人'), ...data.map(row => option(row.id, row.name)))
      loaded = true
      save.disabled = !data.length
      message.textContent = data.length ? '' : '当前企业没有可指派的审批人。'
    } catch (error) {
      message.replaceChildren(error.message + ' ', button('重试', loadReviewers))
    } finally { loading = false }
  }
  panel.ontoggle = loadReviewers
  form.onsubmit = async event => {
    event.preventDefault()
    if (save.disabled || !form.reportValidity()) return
    save.disabled = true
    try {
      await request('/flows', { business_type: kind, flow_name: name.value.trim(), reviewer_id: Number(reviewer.value) })
      await reload()
    } catch (error) {
      message.textContent = error.message
      save.disabled = false
    }
  }
  form.append(save, message)
  panel.append(form)
  if (selectedFlow()) {
    const decision = el('div', undefined, 'oa-config')
    const retire = button('停用所选流程', () => {
      const selected = selectedFlow()
      if (!selected) return
      const notice = el('p', '停用“' + selected.flow_name + '”仅影响新申请，已有申请仍按原流程办理。')
      const confirm = button('确认停用', async () => {
        confirm.disabled = cancel.disabled = true
        try {
          await request('/flows/' + selected.id + '/active', { is_active: false }, 'PATCH')
          await reload()
        } catch (error) {
          notice.textContent = error.message
          confirm.disabled = cancel.disabled = false
        }
      })
      const cancel = button('取消', () => decision.replaceChildren(retire))
      decision.replaceChildren(notice, confirm, cancel)
    })
    decision.append(retire)
    panel.append(decision)
  }
  return panel
}

export function composer(request, onReceipt) {
  const panel = el('section', undefined, 'oa-panel')
  const form = el('form')
  const controls = el('fieldset')
  const category = field(controls, '申请类型', el('select'))
  category.name = 'business_type'
  for (const [id, kind] of Object.entries(kinds)) category.append(option(id, kind.label))
  const flow = field(controls, '审批流程', el('select'))
  Object.assign(flow, { name: 'flow_key', required: true })
  const config = el('div')
  const flowMessage = el('p')
  flowMessage.setAttribute('role', 'status')
  controls.append(flowMessage)
  const title = field(controls, '申请标题', el('input'))
  Object.assign(title, { name: 'title', maxLength: 128, required: true })
  const inputs = el('div', undefined, 'oa-fields')
  controls.append(inputs)
  const reason = field(controls, '事由', el('textarea'))
  Object.assign(reason, { name: 'description', rows: 3, required: true, maxLength: 2000 })
  const submit = el('button', '提交申请', 'oa-primary')
  const feedback = el('p')
  feedback.setAttribute('role', 'status')
  controls.append(submit, feedback)
  form.append(controls)
  panel.append(form, config)

  let fields = []
  let revision = 0
  let attempt = null
  async function loadFlows() {
    const selected = category.value
    const version = ++revision
    flow.disabled = submit.disabled = true
    flow.replaceChildren(option('', '正在读取流程…'))
    config.replaceChildren()
    flowMessage.replaceChildren()
    try {
      const result = await request('/flows?business_type=' + selected)
      if (version !== revision) return
      const rows = result.data
      flow.replaceChildren(...(rows.length ? rows.map(row => option(row.flow_key, row.flow_name)) : [option('', '尚未配置')]))
      flow.disabled = submit.disabled = !rows.length
      if (!rows.length) flowMessage.textContent = '请由企业管理员为此类申请配置审批流程。'
      if (result.can_configure) config.append(configurePanel(selected, request, loadFlows, () => rows.find(row => row.flow_key === flow.value)))
    } catch (error) {
      if (version !== revision) return
      flow.replaceChildren(option('', '流程读取失败'))
      flowMessage.replaceChildren(error.message + ' ', button('重新读取流程', loadFlows))
    }
  }
  function renderKind() {
    inputs.replaceChildren()
    feedback.replaceChildren()
    fields = kinds[category.value].fields.map(([key, label, type]) => {
      const input = field(inputs, label, el('input'))
      Object.assign(input, { name: key, required: true, type: type === 'amount' || type === 'integer' ? 'number' : type })
      if (type === 'amount') Object.assign(input, { min: '0.01', max: '999999999999.99', step: '0.01' })
      if (type === 'integer') Object.assign(input, { min: '1', max: '1000000', step: '1' })
      if (type === 'text') input.maxLength = 128
      return input
    })
    const start = form.elements.namedItem('start_date'), end = form.elements.namedItem('end_date')
    if (start && end) start.oninput = () => { end.min = start.value }
    return loadFlows()
  }
  category.onchange = renderKind
  form.onsubmit = async event => {
    event.preventDefault()
    if (controls.disabled || submit.disabled || !form.reportValidity()) return
    for (const input of [title, reason, ...fields]) {
      if (!input.value.trim()) {
        input.setCustomValidity('请填写此项。')
        input.reportValidity()
        input.oninput = () => input.setCustomValidity('')
        return
      }
    }
    const businessData = Object.fromEntries(fields.map(input => [input.name, input.name === 'copies' ? Number(input.value) : input.value.trim()]))
    const payload = { business_type: category.value, flow_key: flow.value, title: title.value.trim(), description: reason.value.trim(), business_data: businessData }
    const signature = JSON.stringify(payload)
    if (attempt?.signature !== signature) attempt = { signature, key: newKey() }
    controls.disabled = true
    feedback.textContent = '正在提交…'
    try {
      const { data } = await request('/requests', { ...payload, idempotency_key: attempt.key })
      attempt = null
      title.value = reason.value = ''
      for (const input of fields) { input.value = ''; if (input.name === 'end_date') input.min = '' }
      feedback.textContent = ''
      onReceipt(data)
    } catch (error) {
      feedback.textContent = error.message
    } finally { controls.disabled = false }
  }
  void renderKind()
  return panel
}
