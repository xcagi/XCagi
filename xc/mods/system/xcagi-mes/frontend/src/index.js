const states = { draft: '草稿', confirmed: '已下达', in_progress: '生产中', done: '已完工', cancelled: '已取消' }
const steps = {
  draft: ['confirm', 'confirm_order', '下达工单'],
  confirmed: ['consume', 'consume', '确认领料出库'],
  in_progress: ['finish', 'finish', '确认完工入库'],
}

function el(tag, value) {
  const node = document.createElement(tag)
  if (value != null) node.textContent = value
  return node
}

function field(caption, input) {
  const label = el('label', caption + ' ')
  label.append(input)
  return label
}

function choice(value, text) {
  return Object.assign(el('option', text), { value: String(value) })
}

function table(headings, rows) {
  const result = el('table')
  const head = result.createTHead().insertRow()
  for (const name of headings) head.append(el('th', name))
  const body = result.createTBody()
  for (const row of rows) {
    const tr = body.insertRow()
    for (const value of row) tr.insertCell().append(value ?? '—')
  }
  return result
}

function product(line) {
  return line.product_name || '产品 #' + line.product_id
}

function newRequestNumber(prefix) {
  const bytes = crypto.getRandomValues(new Uint8Array(12))
  return prefix + Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
}

export function mount(root, sdk) {
  let active = true
  let permissions = new Set()
  let page = 1
  const controls = el('fieldset')
  controls.className = 'mes-controls'
  const style = el('style', `
    .mes-controls { border: 0; padding: 0; margin: 0; min-width: 0; }
    .mes-controls section { margin: 1.25rem 0; overflow-x: auto; }
    .mes-controls input, .mes-controls select, .mes-controls button { margin: .25rem .5rem .25rem 0; padding: .35rem .5rem; }
    .mes-controls label { display: inline-block; margin-right: .5rem; }
    .mes-controls table { border-collapse: collapse; width: 100%; }
    .mes-controls th, .mes-controls td { text-align: start; padding: .45rem; border-bottom: 1px solid #8886; }
  `)
  const status = el('p')
  status.setAttribute('role', 'status')
  const filter = el('select')
  filter.append(choice('', '全部状态'), ...Object.entries(states).map(([value, label]) => choice(value, label)))
  const editor = el('section')
  const list = el('section')
  const detail = el('section')
  const createTools = el('span')
  const alive = () => active && !sdk.signal.aborted

  async function request(path, method = 'GET', data) {
    const init = { method }
    if (data !== undefined) Object.assign(init, { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) })
    const response = await sdk.request(path, init)
    const body = await response.json()
    if (!alive()) throw new Error('会话已结束')
    if (!response.ok || body.success !== true) {
      const message = body.detail?.message || body.detail || body.message
      throw new Error(response.status < 500 && typeof message === 'string' ? message : '请求失败，请刷新工单核对结果。')
    }
    return body
  }

  async function run(fn) {
    if (!alive() || controls.disabled) return
    controls.disabled = true
    status.textContent = '正在读取或提交…'
    try {
      const message = await fn()
      if (alive()) status.textContent = typeof message === 'string' ? message : ''
    } catch (error) {
      if (alive()) status.textContent = error.message
    } finally {
      if (alive()) controls.disabled = false
    }
  }

  function button(text, fn, validate) {
    const control = el('button', text)
    control.type = 'button'
    control.onclick = () => { if (!validate || validate()) run(fn) }
    return control
  }

  async function warehouses(preferred) {
    const { data } = await request('/warehouses')
    const select = el('select')
    select.required = true
    select.append(choice('', '请选择仓库'), ...data.map(row => choice(row.id, row.name || '仓库 #' + row.id)))
    if (data.some(row => row.id === preferred)) select.value = String(preferred)
    return select
  }

  async function showReports(order, section, offset = 1) {
    const path = '/orders/' + order.id + '/reports'
    const records = await request(path + '?page=' + offset + '&per_page=30')
    section.replaceChildren(el('h3', '工序报工'))
    if (records.data.length) {
      section.append(table(['工序', '工作中心', '班次', '合格数量', '报工人', '报工时间'],
        records.data.map(row => [row.operation, row.work_center, row.shift, row.good_quantity, row.operator, row.reported_at])))
    } else section.append(el('p', '尚无工序报工记录'))
    if (offset > 1) section.append(button('上一页报工', () => showReports(order, section, offset - 1)))
    if (offset * records.per_page < records.total) section.append(button('下一页报工', () => showReports(order, section, offset + 1)))
    if (order.status !== 'in_progress' || !permissions.has('report')) return

    const form = el('form')
    const operation = Object.assign(el('input'), { required: true, maxLength: 64, pattern: '.*\\S.*' })
    const workCenter = Object.assign(el('input'), { required: true, maxLength: 64, pattern: '.*\\S.*' })
    const shift = Object.assign(el('input'), { required: true, maxLength: 64, pattern: '.*\\S.*' })
    const good = Object.assign(el('input'), { type: 'number', min: '1', max: String(order.quantity), step: '1', required: true })
    const requestId = newRequestNumber('RPT-')
    form.append(field('工序名称', operation), field('工作中心', workCenter), field('班次', shift),
      field('本次合格数量', good), el('button', '提交报工'))
    form.onsubmit = event => {
      event.preventDefault()
      if (!form.reportValidity()) return
      run(async () => {
        await request(path, 'POST', { operation: operation.value.trim(), work_center: workCenter.value.trim(),
          shift: shift.value.trim(), good_quantity: Number(good.value), request_id: requestId })
        // A successful receipt consumes this form's identity even if the subsequent read fails.
        section.replaceChildren(button('刷新报工记录', () => showReports(order, section)))
        await showReports(order, section)
        return '工序报工已登记'
      })
    }
    section.append(el('p', '分班次累计同一工序的合格数量。已报工的每道工序均达到计划产量后，可确认完工入库。'), form)
  }

  async function showDetail(id) {
    detail.replaceChildren()
    const { data: order } = await request('/orders/' + id)
    detail.append(el('h2', '工单 ' + order.order_no),
      el('p', product(order) + '　计划产量 ' + order.quantity + '　' + (states[order.status] || order.status)),
      el('h3', '工单用料'),
      table(['原料', '需求量', '已领量', '单位'], order.lines.map(row => [product(row), row.quantity, row.consumed_quantity, row.unit])),
      el('h3', '库存流水'))
    detail.append(order.movements.length ? table(['流水号', '出入库', '产品编号', '仓库编号', '批次', '数量', '经办人', '时间'],
      order.movements.map(row => [row.transaction_id, ({ in: '入库', out: '出库' })[row.transaction_type] || row.transaction_type,
        row.product_id, row.warehouse_id, row.batch_no, row.quantity, row.operator, row.transaction_date])) : el('p', '暂无库存流水'))

    const reports = el('section')
    detail.append(reports)
    // Keep the order and inventory evidence readable if only the report ledger is unavailable.
    try { await showReports(order, reports) } catch (error) {
      if (!alive()) return
      reports.replaceChildren(el('p', '报工记录读取失败'), button('刷新报工记录', () => showReports(order, reports)))
    }

    const next = steps[order.status]
    if (!next || !permissions.has(next[1])) return
    const [action, , label] = next
    let warehouse
    if (action !== 'confirm') {
      warehouse = await warehouses(order.warehouse_id)
      detail.append(field(action === 'consume' ? '领料仓库' : '成品入库仓库', warehouse))
    }
    detail.append(button(label, async () => {
      // Remove the old transition until the persisted state has been read back.
      detail.replaceChildren(button('重新读取工单', () => showDetail(id)))
      await request('/orders/' + id + '/' + action, 'POST', warehouse ? { warehouse_id: Number(warehouse.value) } : undefined)
      await loadList()
      await showDetail(id)
      return label + '已完成'
    }, () => !warehouse || warehouse.reportValidity()))
  }

  async function openEditor() {
    editor.replaceChildren()
    const form = el('form')
    const orderNo = Object.assign(el('input'), { value: newRequestNumber('MO-'), required: true, maxLength: 50, pattern: '.*\\S.*' })
    const quantity = Object.assign(el('input'), { type: 'number', min: '1', max: '2147483647', step: '1', required: true, value: '1' })
    const warehouse = await warehouses()
    const bom = el('select')
    bom.required = true
    const pager = el('span')
    const preview = el('div')
    async function loadBoms(offset) {
      const result = await request('/boms?page=' + offset + '&per_page=30')
      bom.replaceChildren(choice('', '请选择物料清单'), ...result.data.map(row => choice(row.id, row.code + ' · ' + product(row))))
      pager.replaceChildren()
      if (offset > 1) pager.append(button('上一页物料清单', () => loadBoms(offset - 1)))
      if (offset * result.per_page < result.total) pager.append(button('下一页物料清单', () => loadBoms(offset + 1)))
      preview.replaceChildren()
    }
    await loadBoms(1)
    const payload = () => ({ bom_id: Number(bom.value), quantity: Number(quantity.value), warehouse_id: Number(warehouse.value) })
    form.append(field('物料清单', bom), pager, field('计划产量', quantity), field('计划仓库', warehouse))
    form.addEventListener('input', () => preview.replaceChildren())
    if (permissions.has('preview_material_requirements')) form.append(button('预估用料', async () => {
      const { data } = await request('/preview', 'POST', payload())
      preview.replaceChildren(el('p', data.all_materials_sufficient ? '当前可用库存充足' : '当前存在缺料'),
        table(['原料', '需求量', '当前可用', '缺口', '单位'],
          data.materials.map(row => [product(row), row.required_quantity, row.available_quantity, row.shortage_quantity, row.unit])))
    }, () => form.reportValidity()))
    if (permissions.has('create_order')) {
      form.append(field('工单号', orderNo), el('button', '创建草稿'))
    }
    form.onsubmit = event => {
      event.preventDefault()
      if (!permissions.has('create_order') || !form.reportValidity()) return
      run(async () => {
        const { data } = await request('/orders', 'POST', { ...payload(), order_no: orderNo.value.trim() })
        editor.replaceChildren()
        filter.value = ''
        page = 1
        await loadList()
        await showDetail(data.id)
        return '已创建工单 ' + data.order_no
      })
    }
    editor.append(el('h2', permissions.has('create_order') ? '新建生产工单' : '用料预估'), form, preview,
      button('关闭表单', () => editor.replaceChildren()))
  }

  async function loadList() {
    list.replaceChildren()
    createTools.replaceChildren()
    const params = new URLSearchParams({ page: String(page), per_page: '30' })
    if (filter.value) params.set('status', filter.value)
    const result = await request('/orders?' + params)
    permissions = new Set(result.permissions)
    if (permissions.has('query_boms') && (permissions.has('create_order') || permissions.has('preview_material_requirements'))) {
      createTools.append(button(permissions.has('create_order') ? '新建工单' : '用料预估', openEditor))
    }
    list.append(el('h2', '生产工单（' + result.total + '）'))
    if (result.data.length) {
      list.append(table(['工单号', '成品', '计划产量', '状态'], result.data.map(row => [
        button(row.order_no, () => showDetail(row.id)), product(row), row.quantity, states[row.status] || row.status,
      ])))
    } else list.append(el('p', '当前筛选条件下没有工单'))
    if (page > 1) list.append(button('上一页工单', () => { page--; return refresh() }))
    if (page * result.per_page < result.total) list.append(button('下一页工单', () => { page++; return refresh() }))
  }

  function refresh() {
    editor.replaceChildren()
    detail.replaceChildren()
    return loadList()
  }

  filter.onchange = () => { page = 1; run(refresh) }
  controls.append(field('工单状态', filter), button('刷新工单', refresh), createTools, editor, list, detail)
  root.replaceChildren(style, el('h1', 'MES 生产执行管理'), controls, status)
  run(refresh)
  return () => { active = false; root.replaceChildren() }
}
