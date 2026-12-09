// The preview belongs to one stock row and one physical count. A changed selection invalidates it.
function element(tag, text) {
  const node = document.createElement(tag)
  if (text != null) node.textContent = String(text)
  return node
}

function control(parent, label, input) {
  const wrapper = element('label', label + ' ')
  wrapper.append(input)
  parent.append(wrapper)
  return input
}

function button(text, action) {
  const item = element('button', text)
  item.type = 'button'
  item.onclick = action
  return item
}

function directory(select, rows, placeholder) {
  select.replaceChildren(new Option(placeholder, ''))
  for (const row of rows) {
    select.add(new Option([row.code, row.name].filter(Boolean).join(' · '), String(row.id)))
  }
}

const countErrors = {
  inventory_count_stale: '库存已发生变化，请重新预览。',
  inventory_reservation_conflict: '实盘数量低于已预留量，请先核对冻结库存。',
  inventory_ledger_inconsistent: '原库存台账不平衡，请先对账。',
}

export function mountCounts(root, sdk) {
  let active = true
  let listRequest = 0
  let locationRequest = 0
  let draft = 0
  let page = 1
  const filters = element('form')
  const warehouse = control(filters, '仓库', element('select'))
  const location = control(filters, '库位', element('select'))
  const search = control(filters, '商品名称或 SKU', element('input'))
  search.maxLength = 200
  filters.append(element('button', '查询库存'))
  directory(warehouse, [], '全部仓库')
  directory(location, [], '全部库位')
  location.disabled = true
  const message = element('p')
  message.setAttribute('role', 'status')
  const list = element('div')
  const detail = element('section')
  root.replaceChildren(filters, message, list, detail)
  const live = () => active && !sdk.signal.aborted
  function dispose() {
    active = false
    root.replaceChildren()
  }

  async function request(path, body) {
    const res = await sdk.request(path, body ? {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    } : {})
    if (res.status === 401 || res.status === 403) {
      if (live()) {
        dispose()
        root.append(element('p', '仓储权限已变更，请重新进入工作台。'))
      }
      throw Error('权限已变更')
    }
    const data = await res.json()
    if (!res.ok || data.success === false || data.pending_approval || data.reconciliation_required) {
      let problem = countErrors[data.error_code] || countErrors[data.detail]
      if (!problem) problem = data.message || (typeof data.detail === 'string' && data.detail) || '读取失败，请核对后重试。'
      const id = data.task_id || data.approval_request_id
      throw Error(id ? problem + '（任务或审批单 ' + id + '）' : problem)
    }
    return data
  }

  function openCount(stock) {
    const version = ++draft
    const current = () => live() && version === draft
    const form = element('form')
    const amount = control(form, '实盘数量', element('input'))
    amount.required = true
    amount.inputMode = 'decimal'
    amount.pattern = '[0-9]{1,14}([.][0-9]{1,4})?'
    const preview = element('button', '预览差异')
    const review = element('div')
    form.append(preview)
    detail.replaceChildren(element('h3', '盘点 ' + stock.product_name),
      element('p', [stock.warehouse_name, stock.location_code || '未分配库位', stock.batch_no || '无批次'].join(' · ')),
      form, review)
    let previewVersion = 0
    amount.oninput = () => { previewVersion++; review.replaceChildren() }
    form.onsubmit = async (event) => {
      event.preventDefault()
      const attempt = ++previewVersion
      const actual = amount.value
      review.replaceChildren()
      message.textContent = ''
      preview.disabled = true
      try {
        const row = await request('/stock/' + stock.id + '/count-preview', {actual_quantity: actual})
        if (!current() || attempt !== previewVersion) return
        const receiptKey = crypto.randomUUID()
        const confirm = button('确认盘点并提交 ERP', async () => {
          if (confirm.disabled || !current() || attempt !== previewVersion) return
          confirm.disabled = preview.disabled = amount.disabled = true
          try {
            const response = await request('/stock/' + stock.id + '/count', {
              actual_quantity: actual, baseline_version: row.baseline_version, request_id: receiptKey,
            })
            if (!current()) return
            if (response.success !== true) throw Error('尚无 ERP 成功回执，请核对原任务。')
            message.textContent = 'ERP 已确认盘点。'
            await refresh()
          } catch (err) {
            if (current()) {
              // A transport failure can follow a committed booking. Keep its key for a safe retry.
              message.textContent = err.message
              confirm.disabled = preview.disabled = amount.disabled = false
            }
          }
        })
        review.append(element('p', '账面数量 ' + row.book_quantity + '，实盘 ' + actual + '，差异 ' + row.diff + ' ' + (stock.unit || '')), confirm)
      } catch (err) { if (current() && attempt === previewVersion) message.textContent = err.message }
      finally { if (current()) preview.disabled = false }
    }
  }

  async function refresh() {
    const seq = ++listRequest
    draft++
    list.replaceChildren()
    detail.replaceChildren()
    const query = new URLSearchParams({page: String(page), per_page: '20'})
    if (warehouse.value) query.set('warehouse_id', warehouse.value)
    if (location.value) query.set('location_id', location.value)
    if (search.value.trim()) query.set('keyword', search.value.trim())
    try {
      const result = await request('/stock?' + query)
      if (!live() || seq !== listRequest) return
      const table = element('table')
      const header = element('tr')
      for (const column of ['商品', '仓库 / 库位', '批次', '账面', '可用', '预留', '单位']) header.append(element('th', column))
      if (result.can_count) header.append(element('th', '盘点'))
      table.append(header)
      for (const stock of result.data) {
        const row = element('tr')
        for (const value of [stock.product_name, [stock.warehouse_name, stock.location_code || stock.location_name || '未分配库位'].join(' / '),
          stock.batch_no || '—', stock.quantity, stock.available_quantity, stock.reserved_quantity, stock.unit]) row.append(element('td', value))
        if (result.can_count) {
          const action = element('td')
          action.append(button('盘点', () => openCount(stock)))
          row.append(action)
        }
        table.append(row)
      }
      const previous = button('上一页', () => { page--; refresh() })
      const next = button('下一页', () => { page++; refresh() })
      previous.disabled = page <= 1
      next.disabled = page * 20 >= result.total
      list.replaceChildren(result.data.length ? table : element('p', '没有符合条件的库存记录。'),
        previous, element('span', ' 第 ' + page + ' 页，共 ' + result.total + ' 条 '), next)
    } catch (err) { if (live() && seq === listRequest) message.textContent = err.message }
  }
  function searchFirst() {
    message.textContent = ''
    page = 1
    refresh()
  }
  warehouse.onchange = async () => {
    const seq = ++locationRequest
    directory(location, [], '全部库位')
    location.disabled = true
    searchFirst()
    if (!warehouse.value) return
    try {
      const result = await request('/warehouses/' + warehouse.value + '/locations')
      if (live() && seq === locationRequest) {
        directory(location, result.data, '全部库位')
        location.disabled = false
      }
    } catch (err) { if (live() && seq === locationRequest) message.textContent = err.message }
  }
  location.onchange = searchFirst
  filters.onsubmit = (ev) => { ev.preventDefault(); searchFirst() }
  request('/warehouses').then(result => {
    if (live()) directory(warehouse, result.data, '全部仓库')
  }).catch(err => { if (live()) message.textContent = err.message })
  refresh()
  return dispose
}
