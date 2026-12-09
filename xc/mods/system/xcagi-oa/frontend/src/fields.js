export const kinds = {
  oa_leave: { label: '请假', fields: [
    ['leave_type', '假别', 'text'], ['start_date', '开始日期', 'date'], ['end_date', '结束日期', 'date'],
  ] },
  oa_travel: { label: '出差', fields: [
    ['destination', '目的地', 'text'], ['start_date', '出发日期', 'date'], ['end_date', '返程日期', 'date'],
  ] },
  oa_expense: { label: '费用报销', fields: [
    ['category', '费用类别', 'text'], ['expense_date', '费用发生日期', 'date'], ['amount', '报销金额（元）', 'amount'],
  ] },
  oa_seal: { label: '用印', fields: [
    ['document_name', '文件名称', 'text'], ['seal_type', '印章种类', 'text'], ['copies', '用印份数', 'integer'],
  ] },
}

export function el(tag, text, className) {
  const item = document.createElement(tag)
  if (text !== undefined) item.textContent = text
  if (className) item.className = className
  return item
}

export function button(label, onClick, className) {
  const item = el('button', label, className)
  item.type = 'button'
  item.onclick = onClick
  return item
}

export function field(parent, label, input) {
  const wrapper = el('label', undefined, 'oa-field')
  wrapper.append(el('span', label), input)
  parent.append(wrapper)
  return input
}

export function option(value, label) {
  const item = el('option', label)
  item.value = value
  return item
}

export function newKey() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('')
}
