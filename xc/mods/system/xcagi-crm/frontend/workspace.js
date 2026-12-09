import { inject } from 'vue'

// Local customer deployments may open the workspace by LAN HTTP. getRandomValues
// is available there even when the browser restricts randomUUID to HTTPS.
export function formRequestId() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

export const crmSdkKey = Symbol('crm-sdk')
export function useCrmApi() {
  const sdk = inject(crmSdkKey)
  async function request(path, init) {
    const response = await sdk.request(path, init)
    const body = await response.json()
    if (!response.ok || body.success !== true) {
      const detail = body.detail?.message || body.detail || body.message
      throw Error(typeof detail === 'string' ? detail : (detail?.message || 'CRM 请求失败'))
    }
    return body
  }
  return {
    read(path, params = {}) {
      const search = new URLSearchParams(params).toString()
      return request(path + (search ? '?' + search : ''))
    },
    write(path, data, method = 'POST') {
      return request(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) })
    },
  }
}

export const sections = {
  leads: { label: '销售线索', singular: '线索', columns: [
    ['name', '线索名称'], ['company', '公司'], ['contact_name', '联系人'], ['phone', '联系电话'],
    ['source', '来源'], ['status', '状态'],
  ] },
  customers: { label: '客户档案', singular: '客户', columns: [
    ['customer_name', '客户名称'], ['contact_person', '主联系人'], ['contact_phone', '联系电话'],
    ['contact_address', '地址'],
  ] },
  contacts: { label: '联系人', singular: '联系人', columns: [
    ['name', '姓名'], ['customer_id', '客户编号'], ['title', '职务'], ['phone', '联系电话'], ['email', '邮箱'],
  ] },
  opportunities: { label: '销售商机', singular: '商机', columns: [
    ['name', '商机名称'], ['customer_id', '客户编号'], ['stage', '销售阶段'],
    ['amount', '预计金额'], ['quote_id', 'ERP 报价编号'],
  ] },
  followups: { label: '跟进记录', singular: '跟进', columns: [
    ['content', '沟通记录'], ['created_at', '记录时间'], ['next_action', '下一步'],
    ['next_at', '待办时间'], ['followup_state', '待办状态'],
  ] },
}
export const stages = {
  new: '新建', qualified: '已确认需求', proposal: '方案报价', won: '赢单', lost: '输单',
}
const leadStates = { new: '新线索', open: '待转化', converted: '已转化' }
export const activeOpportunity = row => !['won', 'lost'].includes(row.stage)
export function cell(row, field) {
  const value = row[field]
  if (field === 'followup_state') {
    if (row.completed_at) return '已完成'
    if (!row.next_at) return '无待办'
    return new Date(row.next_at) <= new Date() ? '已到期' : '待跟进'
  }
  if (value == null || value === '') return '—'
  if (field === 'status') return leadStates[value] || value
  if (field === 'stage') return stages[value] || value
  if (['created_at', 'next_at'].includes(field)) return new Date(value).toLocaleString('zh-CN', { hour12: false })
  if (field === 'amount') return Number(value).toLocaleString('zh-CN', { minimumFractionDigits: 2 })
  return value
}
