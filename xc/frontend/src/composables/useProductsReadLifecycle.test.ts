import { afterEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import customersApi from '@/api/customers'
import { createProductListLoader, createProductUnitsLoader } from './useProductsReadLifecycle'

describe('ERP product list paging', () => {
  it('loads each server page once and stops when the declared total is reached', async () => {
    const page = ref(1)
    const hasMore = ref(false)
    const requestId = ref(0)
    const fetchProducts = vi.fn().mockImplementation(async ({ page: requestedPage }) => ({
      success: true,
      total: 225,
      data: Array.from({ length: requestedPage < 3 ? 100 : 25 }, (_, i) => ({ id: (requestedPage - 1) * 100 + i })),
    }))
    const loader = createProductListLoader({
      store: { fetchProducts } as never,
      page, hasMore, requestId,
      query: () => ({ per_page: 100 }),
    })
    await loader()
    expect(fetchProducts).toHaveBeenLastCalledWith({ per_page: 100, page: 1 }, { append: false })
    expect(hasMore.value).toBe(true)
    await loader(false)
    expect(fetchProducts).toHaveBeenLastCalledWith({ per_page: 100, page: 2 }, { append: true })
    expect(hasMore.value).toBe(true)
    await loader(false)
    expect(fetchProducts).toHaveBeenLastCalledWith({ per_page: 100, page: 3 }, { append: true })
    expect(hasMore.value).toBe(false)
    expect(page.value).toBe(4)
  })

  it('does not advance pagination after an unsuccessful business read', async () => {
    const page = ref(1)
    const hasMore = ref(false)
    const requestId = ref(0)
    const fetchProducts = vi.fn().mockResolvedValue({ success: false, message: '权限撤销' })
    const loader = createProductListLoader({
      store: { fetchProducts } as never,
      page, hasMore, requestId,
      query: () => ({ per_page: 100 }),
    })
    await loader()
    expect(page.value).toBe(1)
    expect(hasMore.value).toBe(false)
  })
  it('prevents overlapping append and stops at the final page', async () => {
    const page = ref(1), hasMore = ref(false), requestId = ref(0)
    let finish!: (value: unknown) => void
    const fetchProducts = vi.fn()
      .mockResolvedValueOnce({ success: true, total: 2, data: [{ id: 1 }] })
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const loader = createProductListLoader({ store: { fetchProducts } as never, page, hasMore, requestId, query: () => ({ per_page: 1 }) })
    await loader()
    const pending = loader(false)
    await loader(false)
    expect(fetchProducts).toHaveBeenCalledTimes(2)
    finish({ success: true, total: 2, data: [{ id: 2 }] })
    await pending
    expect(page.value).toBe(3)
    expect(hasMore.value).toBe(false)
    await loader(false)
    expect(fetchProducts).toHaveBeenCalledTimes(2)
  })

  it('loads product units with an allowed per_page within the 1..100 server limit', async () => {
    const spy = vi.spyOn(customersApi, 'getCustomers').mockResolvedValue({
      success: true,
      data: [{ id: 1, unit_name: '客户甲', customer_name: '客户甲' }],
    } as never)
    try {
      const units = ref<string[]>([])
      const store = { captureProductsScope: () => ({}), isProductsScopeCurrent: () => true } as never
      await createProductUnitsLoader(store, units)()
      expect(spy).toHaveBeenCalledWith({ page: 1, per_page: 100 }, expect.objectContaining({ signal: expect.any(AbortSignal) }))
      expect(units.value).toEqual(['客户甲'])
    } finally {
      spy.mockRestore()
    }
  })
})

describe('shared product unit paging', () => {
  const stableStore = () => ({ captureProductsScope: () => 0, isProductsScopeCurrent: () => true }) as never
  const batch = (page: number, count: number, total: number) => ({
    success: true, total,
    data: Array.from({ length: count }, (_, i) => ({
      id: (page - 1) * 100 + i + 1,
      customer_name: i === 0 ? '共同' : '客户' + ((page - 1) * 100 + i + 1),
    })),
  })
  afterEach(() => { vi.restoreAllMocks() })

  it('reads all 225 rows in three allowed pages and deduplicates unit names', async () => {
    const spy = vi.spyOn(customersApi, 'getCustomers').mockImplementation(async ({ page }) =>
      batch(Number(page), page === 3 ? 25 : 100, 225))
    const units = ref<string[]>([])
    await createProductUnitsLoader(stableStore(), units)()
    expect(spy.mock.calls.map(([params]) => params)).toEqual([
      { page: 1, per_page: 100 }, { page: 2, per_page: 100 }, { page: 3, per_page: 100 },
    ])
    expect(units.value).toHaveLength(223)
    expect(units.value).toContain('客户225')
    expect(units.value.filter(name => name === '共同')).toHaveLength(1)
  })

  it('clears units on a business failure on page two without publishing partial data', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const spy = vi.spyOn(customersApi, 'getCustomers')
      .mockResolvedValueOnce(batch(1, 100, 225))
      .mockResolvedValueOnce({ success: false, message: '权限撤销' })
    const units = ref(['旧单位'])
    await createProductUnitsLoader(stableStore(), units)()
    expect(spy).toHaveBeenCalledTimes(2)
    expect(units.value).toEqual([])
  })

  it('stops after scope change before requesting the next page', async () => {
    let epoch = 0
    const spy = vi.spyOn(customersApi, 'getCustomers').mockImplementation(async () => {
      epoch++
      return batch(1, 100, 225)
    })
    const units = ref<string[]>([])
    const store = { captureProductsScope: () => epoch, isProductsScopeCurrent: (scope: number) => scope === epoch } as never
    await createProductUnitsLoader(store, units)()
    expect(spy).toHaveBeenCalledTimes(1)
    expect(units.value).toEqual([])
  })

  it('cancels an older refresh and prevents its late reply from replacing the newer result', async () => {
    let finish!: (value: Awaited<ReturnType<typeof customersApi.getCustomers>>) => void
    const spy = vi.spyOn(customersApi, 'getCustomers')
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
      .mockResolvedValueOnce({ success: true, total: 1, data: [{ id: 1, name: '新单位' }] })
    const units = ref<string[]>([])
    const load = createProductUnitsLoader(stableStore(), units)
    const pending = load()
    const signal = spy.mock.calls[0][1]?.signal
    await load()
    expect(signal?.aborted).toBe(true)
    finish(batch(1, 100, 225))
    await pending
    expect(spy).toHaveBeenCalledTimes(2)
    expect(units.value).toEqual(['新单位'])
  })

  it.each([
    ['repeated rows', batch(1, 100, 225)],
    ['early empty page', batch(2, 0, 225)],
    ['changed total', batch(2, 100, 226)],
  ] as const)('rejects %s instead of publishing a misleading partial directory', async (_label, secondPage) => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const spy = vi.spyOn(customersApi, 'getCustomers')
      .mockResolvedValueOnce(batch(1, 100, 225))
      .mockResolvedValueOnce(secondPage)
    const units = ref(['旧单位'])
    await createProductUnitsLoader(stableStore(), units)()
    expect(spy).toHaveBeenCalledTimes(2)
    expect(units.value).toEqual([])
  })

  it('rejects a full page without total rather than making unbounded requests', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const spy = vi.spyOn(customersApi, 'getCustomers').mockResolvedValue({
      success: true, data: batch(1, 100, 100).data,
    })
    const units = ref(['旧单位'])
    await createProductUnitsLoader(stableStore(), units)()
    expect(spy).toHaveBeenCalledTimes(1)
    expect(units.value).toEqual([])
  })
})
