import { onActivated, onBeforeUnmount, onDeactivated, onMounted, watch, type Ref } from 'vue'
import type { useProductsStore } from '@/stores/products'
import type { ProductQueryParams } from '@/types/product'
import customersApi from '@/api/customers'
import { createLatestBusinessRead, requireBusinessSuccess } from '@/utils/businessPageLifecycle'

export function useProductsReadLifecycle(options: {
  store: ReturnType<typeof useProductsStore>
  loadProducts: () => Promise<void>
  loadUnits: () => Promise<void>
  resetScope: () => void
  invalidateEditing: () => void
}): { refreshProducts: () => void } {
  let active = false
  const refreshProducts = () => {
    void options.loadUnits()
    void options.loadProducts()
  }
  function activate(): void {
    if (active) return
    active = true
    options.invalidateEditing()
    options.store.syncReadScope()
    refreshProducts()
  }
  onMounted(activate)
  onActivated(activate)
  onDeactivated(() => { active = false })
  onBeforeUnmount(() => { active = false })
  watch(() => options.store.scopeEpoch, options.resetScope, { flush: 'sync' })
  watch(() => options.store.invalidationVersion, options.invalidateEditing, { flush: 'sync' })
  watch(() => [options.store.invalidationVersion, options.store.mutating], () => {
    if (active && !options.store.mutating && !options.store.fresh) refreshProducts()
  })
  return { refreshProducts }
}

export function createProductListLoader(options: {
  store: ReturnType<typeof useProductsStore>
  query: () => ProductQueryParams
  page: Ref<number>
  hasMore: Ref<boolean>
  requestId: Ref<number>
}) {
  let inFlight: number | null = null
  return async (reset = true): Promise<void> => {
    if (!reset && (inFlight !== null || !options.hasMore.value)) return
    const id = ++options.requestId.value
    inFlight = id
    try {
      if (reset) { options.page.value = 1; options.hasMore.value = false }
      const query = options.query()
      const requestedPage = options.page.value
      const result = await options.store.fetchProducts({ ...query, page: requestedPage }, { append: !reset })
      if (id !== options.requestId.value) return
      if (result?.success) {
        const batchSize = Array.isArray(result.data) ? result.data.length : 0
        const pageSize = Math.max(1, Number(query.per_page) || 100)
        const total = Number(result.total) || 0
        options.hasMore.value = total > 0 ? requestedPage * pageSize < total : batchSize >= pageSize
        options.page.value = requestedPage + 1
      }
    } finally {
      if (inFlight === id) inFlight = null
    }
  }
}

export function createProductUnitsLoader(store: ReturnType<typeof useProductsStore>, units: Ref<string[]>) {
  const latest = createLatestBusinessRead()
  return async (): Promise<void> => {
    const scope = store.captureProductsScope()
    const read = latest.begin()
    const current = () => read.isCurrent() && store.isProductsScopeCurrent(scope)
    const pageSize = 100
    const names = new Set<string>()
    const ids = new Set<number>()
    let total: number | undefined
    try {
      for (let page = 1; ; page++) {
        if (!current()) return
        const response = await customersApi.getCustomers({ page, per_page: pageSize }, { signal: read.signal })
        if (!current()) return
        requireBusinessSuccess(response, '加载客户/购买单位失败')
        const rows = response.data
        if (!Array.isArray(rows) || rows.length > pageSize) throw new Error('客户分页响应无效')
        if (page === 1) {
          total = response.total
          // Older single-page responses may omit total; a full page cannot prove completion.
          if (total === undefined && rows.length < pageSize) total = rows.length
          if (typeof total !== 'number' || !Number.isSafeInteger(total) || total < 0) throw new Error('客户分页总数无效')
        } else if (response.total !== total) {
          throw new Error('客户分页总数已变化，请重新加载')
        }
        if (total === undefined || rows.length !== Math.min(pageSize, total - (page - 1) * pageSize)) throw new Error('客户分页数据不完整')
        for (const row of rows) {
          if (row.id != null) {
            if (ids.has(row.id)) throw new Error('客户分页出现重复记录，请重新加载')
            ids.add(row.id)
          }
          const name = ('unit_name' in row ? row.unit_name : null) || ('customer_name' in row ? row.customer_name : null) || row.name
          if (typeof name === 'string' && name) names.add(name)
        }
        if (page * pageSize >= total) break
      }
      if (current()) units.value = [...names]
    } catch (error) {
      if (!current()) return
      console.error('加载产品单位失败:', error)
      units.value = []
    } finally {
      read.finish()
    }
  }
}

export function useProductListControls(options: {
  searchPending: Ref<boolean>
  selectedIds: Ref<(string | number)[]>
  loading: Readonly<Ref<boolean>>
  hasMore: Ref<boolean>
  loadProducts: ReturnType<typeof createProductListLoader>
}) {
  const { searchPending, selectedIds, loading, hasMore, loadProducts } = options
  let searchTimer: ReturnType<typeof setTimeout> | null = null;
  let searchRevision = 0;
  function cancelProductSearch() {
    if (searchTimer !== null) clearTimeout(searchTimer);
    searchTimer = null;
    searchRevision++;
    searchPending.value = false;
  }
  function scheduleProductSearch() {
    cancelProductSearch();
    selectedIds.value = [];
    searchPending.value = true;
    const revision = searchRevision;
    searchTimer = setTimeout(async () => {
      try { await loadProducts(); }
      finally { if (revision === searchRevision) searchPending.value = false; }
    }, 280);
  }
  function changeProductUnit() {
    cancelProductSearch();
    selectedIds.value = [];
    void loadProducts();
  }
  onDeactivated(cancelProductSearch);
  onBeforeUnmount(cancelProductSearch);

  let isLoadingMore = false;

  const loadMoreProducts = async () => {
    if (loading.value || !hasMore.value || isLoadingMore) return;
    isLoadingMore = true;
    try {
      await loadProducts(false);
    } finally {
      isLoadingMore = false;
    }
  };

  return { cancelProductSearch, scheduleProductSearch, changeProductUnit, loadMoreProducts }
}
