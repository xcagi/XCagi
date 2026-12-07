import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import MyStoreView from './MyStoreView.vue'
import { api } from '../api'

enableAutoUnmount(afterEach)

vi.mock('../api', () => ({ api: {
  myStore: vi.fn(),
  paymentMyPlan: vi.fn(),
  downloadItem: vi.fn(),
  installPurchasedItem: vi.fn(),
  getAssetInstallCommand: vi.fn(),
} }))

const mountStore = () => mount(MyStoreView, {
  global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } },
})
const gatewayError = 'HTTP 502 Bad Gateway（上游不可用或连接被重置）'

beforeEach(() => {
  vi.resetAllMocks()
})

describe('purchased asset page', () => {
  it('renders only confirmed purchased assets and never requests the payment plan', async () => {
    vi.mocked(api.myStore).mockResolvedValue({
      items: [{ purchase_id: 1, catalog_id: 9, name: '已购 AI 员工', artifact: 'employee_pack', version: '1.0', price_paid: 99 }],
    })
    const wrapper = mountStore()
    await flushPromises()
    expect(wrapper.text()).toContain('已购 AI 员工')
    expect(wrapper.text()).toContain('一键安装到我的 XCMAX')
    expect(wrapper.text()).not.toContain('当前套餐')
    expect(api.myStore).toHaveBeenCalledTimes(1)
    expect(api.paymentMyPlan).not.toHaveBeenCalled()
  })

  it('does not expose gateway details or claim the user has no purchases on failure', async () => {
    vi.mocked(api.myStore).mockRejectedValue(new Error(gatewayError))
    const wrapper = mountStore()
    await flushPromises()
    expect(wrapper.text()).toContain('暂时无法加载已购资产')
    expect(wrapper.text()).not.toContain('HTTP 502')
    expect(wrapper.text()).not.toContain('您还没有购买任何商品')
    expect(api.paymentMyPlan).not.toHaveBeenCalled()
  })

  it('shows the empty state only after a successful empty response', async () => {
    vi.mocked(api.myStore).mockResolvedValue({ items: [] })
    const wrapper = mountStore()
    await flushPromises()
    expect(wrapper.text()).toContain('您还没有购买任何商品')
    expect(wrapper.text()).not.toContain('暂时无法加载已购资产')
  })
})
