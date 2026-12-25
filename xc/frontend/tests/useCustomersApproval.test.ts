import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

const appAlert = vi.fn().mockResolvedValue(undefined)
const createCustomer = vi.fn()

vi.mock('@/api/customers', () => ({
  default: {
    getCustomers: vi.fn().mockResolvedValue({ success: true, data: [], total: 0 }),
    createCustomer: (...args: unknown[]) => createCustomer(...args),
  },
}))
vi.mock('@/api/orders', () => ({ default: {} }))
vi.mock('@/api/templatePreview', () => ({ default: {} }))
vi.mock('@/utils/appDialog', () => ({ appAlert: (...args: unknown[]) => appAlert(...args) }))
vi.mock('@/composables/useRecordFocusQuery', () => ({
  useRecordFocusQuery: () => ({ keyword: ref(''), focusId: ref(null) }),
}))
vi.mock('@/composables/useIndustryFieldSchema', () => ({
  useIndustryFieldSchema: () => ({ entity: ref('客户') }),
}))
vi.mock('@/composables/useCoreNavLabel', () => ({ useCoreNavLabel: () => ref('客户管理') }))

import { useCustomers } from '../../mods/bridge/xcagi-erp-domain-bridge/frontend/views/customers/useCustomers'

describe('useCustomers approval submission handling', () => {
  beforeEach(() => {
    appAlert.mockClear()
    createCustomer.mockReset()
  })

  it('treats pending_approval receipt as submitted for approval instead of creation failure', async () => {
    createCustomer.mockResolvedValue({
      success: false,
      pending_approval: true,
      error_code: 'approval_required',
      execution_state: 'waiting_approval',
      message: '该 ERP 操作已创建审批请求，审批前不会执行。',
    })
    const vm = useCustomers()
    vm.openAddModal()
    vm.addForm.value.customer_name = '测试客户A'
    await vm.saveAdd()
    expect(vm.showAddModal.value).toBe(false)
    const messages = appAlert.mock.calls.map(call => String(call[0]))
    expect(messages.some(m => m.includes('已提交审批'))).toBe(true)
    expect(messages.some(m => m.includes('创建失败'))).toBe(false)
  })

  it('still reports real creation failures', async () => {
    createCustomer.mockResolvedValue({ success: false, message: '名称重复' })
    const vm = useCustomers()
    vm.openAddModal()
    vm.addForm.value.customer_name = '测试客户A'
    await vm.saveAdd()
    const messages = appAlert.mock.calls.map(call => String(call[0]))
    expect(messages.some(m => m.includes('创建失败') && m.includes('名称重复'))).toBe(true)
  })
})
