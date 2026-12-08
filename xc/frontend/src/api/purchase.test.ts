import { describe, it, expect, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import PurchaseView from '../../../mods/bridge/xcagi-erp-domain-bridge/frontend/views/PurchaseView.vue'
const mocks = vi.hoisted(() => ({ get: vi.fn(async () => ({ success: true, data: [] })), post: vi.fn(), alert: vi.fn(async () => {}), prompt: vi.fn(), confirm: vi.fn() }))
vi.mock('@/api', () => ({ get: mocks.get, post: mocks.post, productsApi: { getProducts: mocks.get } }))
vi.mock('@/utils/appDialog', () => ({ appAlert: mocks.alert, appConfirm: mocks.confirm, appPrompt: mocks.prompt }))
describe('purchase receipt', () => {
  it('receives remaining order quantity into an explicitly selected warehouse and reads it back', async () => {
    const wrapper = mount(PurchaseView)
    await flushPromises()
    const vm = wrapper.vm as any
    const order = { id: 8, order_no: 'P-8', supplier_id: 3, status: 'approved', items: [{ id: 9, product_id: 4, quantity: 10, received_quantity: 2, unit_price: 12.5 }] }
    mocks.get.mockResolvedValueOnce({ success: true, data: [{ id: 5, name: '验收仓库' }] } as any)
    await vm.receiveOrder(order)
    expect(vm.orderForm.items[0]).toMatchObject({ order_item_id: 9, quantity: 8 })
    await vm.saveOrder()
    expect(mocks.post).not.toHaveBeenCalled()
    vm.receiveWarehouse = 5
    vm.orderForm.items[0].quantity = 9
    await vm.saveOrder()
    expect(mocks.post).not.toHaveBeenCalled()
    vm.orderForm.items[0].quantity = 8
    mocks.prompt.mockResolvedValueOnce(null)
    await vm.createWarehouse()
    expect(mocks.post).not.toHaveBeenCalled()
    mocks.post.mockResolvedValueOnce({ success: true, data: { id: 12 } })
    await wrapper.find('.modal-footer .btn-primary').trigger('click'); await flushPromises()
    expect(mocks.post).toHaveBeenCalledWith('/api/purchase/inbounds', expect.objectContaining({ order_id: 8, supplier_id: 3, warehouse_id: 5, items: [expect.objectContaining({ order_item_id: 9, quantity: 8 })] }))
    expect(vm.activeTab).toBe('inbounds')
    expect(mocks.get).toHaveBeenLastCalledWith('/api/purchase/inbounds', {order_id: 8})
    expect(wrapper.text()).toContain('采购订单 P-8 的入库回执')
    wrapper.unmount()
  })

  it('does not reopen a former account order after a delayed receipt submission', async () => {
    mocks.get.mockClear()
    mocks.post.mockReset()
    mocks.alert.mockClear()
    let finish!: (result: unknown) => void
    mocks.post.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const wrapper = mount(PurchaseView)
    try {
      await flushPromises()
      const vm = wrapper.vm as any
      const order = {id: 91, order_no: 'FORMER-91', supplier_id: 3, status: 'approved',
        items: [{id: 42, product_id: 4, quantity: 1, received_quantity: 0, unit_price: 3}]}
      mocks.get.mockResolvedValueOnce({success: true, data: [{id: 5, name: '原账户仓库'}]} as any)
      await vm.receiveOrder(order)
      vm.receiveWarehouse = 5
      const pending = vm.saveOrder()
      expect(mocks.post).toHaveBeenCalledTimes(1)
      productReadAccountEpoch.value++
      finish({success: true, data: {id: 100}})
      await pending
      await flushPromises()
      expect(wrapper.find('.modal.active').exists()).toBe(false)
      expect(vm.activeTab).toBe('orders')
      expect(mocks.get).not.toHaveBeenCalledWith('/api/purchase/inbounds', {order_id: 91})
      expect(mocks.alert).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })
})
