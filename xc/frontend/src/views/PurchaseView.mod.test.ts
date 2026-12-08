import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'

const { getMock, postMock, appAlert, appConfirm } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  appAlert: vi.fn(),
  appConfirm: vi.fn(),
}))

vi.mock('@/api', () => ({
  get: getMock,
  post: postMock,
  productsApi: { getProducts: vi.fn().mockResolvedValue({ success: true, data: [{ id: 3, name: '商品 A', price: 5 }] }) },
}))
vi.mock('@/utils/appDialog', () => ({
  appAlert,
  appConfirm,
  appPrompt: vi.fn(),
}))

import PurchaseView from '../../../mods/bridge/xcagi-erp-domain-bridge/frontend/views/PurchaseView.vue'

describe('ERP purchase UI read/write guarantees', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    appAlert.mockResolvedValue(undefined)
    appConfirm.mockResolvedValue(true)
    getMock.mockImplementation((path: string) => Promise.resolve({
      success: true,
      data: path === '/api/purchase/suppliers' ? [{ id: 2, code: 'S-2', name: '供应商 A' }] : [],
    }))
    postMock.mockResolvedValue({ success: true, data: { id: 15 } })
  })

  it('ignores the older purchase filter result after a newer selection resolves', async () => {
    let finishOld!: (response: unknown) => void
    getMock.mockImplementation((path: string, params?: { status?: string }) => {
      if (path === '/api/purchase/orders' && params?.status === 'approved') {
        return new Promise((resolve) => { finishOld = resolve })
      }
      if (path === '/api/purchase/orders' && params?.status === 'draft') {
        return Promise.resolve({ success: true, data: [{ id: 2, order_no: 'NEW-DRAFT', total_amount: 3, status: 'draft' }] })
      }
      return Promise.resolve({ success: true, data: [] })
    })
    const wrapper = mount(PurchaseView)
    await flushPromises()
    const filter = wrapper.get('.search-box select')
    await filter.setValue('approved')
    await filter.setValue('draft')
    await flushPromises()
    expect(wrapper.text()).toContain('NEW-DRAFT')
    finishOld({ success: true, data: [{ id: 1, order_no: 'OLD-APPROVED', total_amount: 9, status: 'approved' }] })
    await flushPromises()
    expect(wrapper.text()).toContain('NEW-DRAFT')
    expect(wrapper.text()).not.toContain('OLD-APPROVED')
    wrapper.unmount()
  })

  it('traces paginated inbound receipts to the selected purchase order', async () => {
    const order = { id: 3, order_no: 'BUY-3', status: 'completed' }
    getMock.mockImplementation((path: string, params: { order_id?: number; page?: number } = {}) => {
      const data = path.endsWith('/orders') ? [order] : path.endsWith('/inbounds')
        ? [{ id: 1, inbound_no: params.order_id === 3 ? 'RECEIPT-' + (params.page || 1) : 'ALL' }] : []
      return Promise.resolve({ success: true, data, total: 2, per_page: 1 })
    })
    const wrapper = mount(PurchaseView)
    try {
      await flushPromises()
      const button = (label: string) => wrapper.findAll('button').find(item => item.text() === label)!
      await button('查看入库回执').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('采购订单 BUY-3 的入库回执')
      expect(wrapper.text()).toContain('RECEIPT-1')
      await button('下一页').trigger('click')
      await flushPromises()
      expect(getMock).toHaveBeenCalledWith('/api/purchase/inbounds', { order_id: 3, page: 2 })
      expect(wrapper.text()).toContain('RECEIPT-2')
      await button('显示全部入库单').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('ALL')
      expect(wrapper.text()).not.toContain('RECEIPT-2')
      expect(postMock).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('discards a pending original-order receipt response on account change', async () => {
    let finishOld!: (response: unknown) => void
    getMock.mockImplementation((path: string, params: {order_id?: number} = {}) => {
      if (path.endsWith('/inbounds') && params.order_id === 3) {
        return new Promise(resolve => { finishOld = resolve })
      }
      return Promise.resolve({success: true, data: path.endsWith('/orders')
        ? [{id: 3, order_no: 'ORIGINAL', status: 'completed'}] : []})
    })
    const wrapper = mount(PurchaseView)
    try {
      await flushPromises()
      await wrapper.findAll('button').find(button => button.text() === '查看入库回执')!.trigger('click')
      expect(wrapper.text()).toContain('采购订单 ORIGINAL 的入库回执')
      productReadAccountEpoch.value++
      finishOld({success: true, data: [{id: 2, inbound_no: 'OLD-RECEIPT'}]})
      await flushPromises()
      expect(wrapper.text()).not.toContain('ORIGINAL')
      expect(wrapper.text()).not.toContain('OLD-RECEIPT')
      expect(wrapper.text()).toContain('暂无入库记录')
    } finally {
      wrapper.unmount()
    }
  })

  it('locks duplicate purchase form submission and refreshes the order list', async () => {
    let finishWrite!: (response: unknown) => void
    postMock.mockImplementation(() => new Promise((resolve) => { finishWrite = resolve }))
    const wrapper = mount(PurchaseView)
    await flushPromises()
    const state = wrapper.vm as unknown as {
      showOrderModal: () => void
      orderForm: { supplier_id: number; items: Array<{ product_id: number; quantity: number; unit_price: number; amount: number }> }
    }
    state.showOrderModal()
    state.orderForm.supplier_id = 2
    state.orderForm.items = [{ product_id: 3, quantity: 2, unit_price: 5, amount: 10 }]
    await flushPromises()
    const save = wrapper.get('.modal.active .modal-footer .btn-primary')
    await save.trigger('click')
    expect(save.attributes('disabled')).toBeDefined()
    await save.trigger('click')
    expect(postMock).toHaveBeenCalledTimes(1)
    finishWrite({ success: true, data: { id: 15 } })
    await flushPromises()
    expect(wrapper.find('.modal.active').exists()).toBe(false)
    expect(appAlert).toHaveBeenCalledWith('保存成功')
    expect(getMock.mock.calls.filter(([endpoint]) => endpoint === '/api/purchase/orders').length).toBeGreaterThan(1)
    wrapper.unmount()
  })

  it('rejects invalid quantity and negative purchase price before calling the server', async () => {
    const wrapper = mount(PurchaseView)
    await flushPromises()
    const state = wrapper.vm as unknown as {
      showOrderModal: () => void
      orderForm: { supplier_id: number; items: Array<{ product_id: number; quantity: number; unit_price: number; amount: number }> }
    }
    state.showOrderModal()
    state.orderForm.supplier_id = 2
    state.orderForm.items = [{ product_id: 3, quantity: 0, unit_price: -1, amount: 0 }]
    await flushPromises()
    await wrapper.get('.modal.active .modal-footer .btn-primary').trigger('click')
    await flushPromises()
    expect(postMock).not.toHaveBeenCalled()
    expect(appAlert).toHaveBeenCalledWith('第 1 行数量或单价无效')
    wrapper.unmount()
  })

  it('renders a retryable error instead of an empty order table after read failure', async () => {
    getMock.mockImplementation((path: string) => path === '/api/purchase/orders'
      ? Promise.reject(new Error('采购数据暂不可用'))
      : Promise.resolve({ success: true, data: [] }))
    const wrapper = mount(PurchaseView)
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('采购数据暂不可用')
    expect(wrapper.text()).not.toContain('暂无订单数据')
    wrapper.unmount()
  })
})
