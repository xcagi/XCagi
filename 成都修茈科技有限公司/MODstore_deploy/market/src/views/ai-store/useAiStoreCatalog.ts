// 拆分自 AiStoreView.vue：目录加载、导航与筛选逻辑（逻辑逐字迁移，行为不变）。
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { classifyMarketItem, type MarketType } from '../../../../../../xc/frontend/src/constants/marketCatalogClassification'
import { MARKET_DEFAULT_EMPLOYEE_TAB } from '../../../../../../xc/frontend/src/constants/modStoreNavigation'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../../api'
import { useAuthStore } from '../../stores/auth'
import { ApiError } from '../../infrastructure/http/client'
import {
  OFFICE_AUX_PACK_1_COLLECTION,
  OFFICE_AUX_GROUP_ORDER,
  OFFICE_AUX_PACK_1_PKG_IDS,
  OFFICE_EMPLOYEE_COLLECTION,
  OFFICE_EMPLOYEE_PKG_IDS,
  OFFICE_GROUP_LABELS,
  OFFICE_GROUP_ORDER,
  employeePackIconKind,
  isOfficeAuxPack1Pkg,
  isOfficeEmployeePkg,
  type EmployeePackIconKind,
} from '../../constants/officeEmployeePack'
import { WORKFLOW_EMPLOYEE_COLLECTION } from '../../constants/workflowEmployeePack'
import { HOST_FOUNDATION_COLLECTION } from '../../constants/hostFoundationPack'
import type { AiStoreDisplayGroup, AiStoreItem, CatalogFacets, StoreNavId, StoreNavTab } from './aiStoreTypes'

export function useAiStoreCatalog() {
  const loading = ref(true)
  const err = ref('')
  const items = ref<AiStoreItem[]>([])
  const total = ref(0)
  const activeTheme = ref<'host_foundation' | 'office' | 'office_aux' | 'workflow' | ''>('')
  const storeNav = ref<StoreNavId>('all')
  const marketType = ref<MarketType>('employee')
  const defaultEmployeeNav: StoreNavId = useAuthStore().hasToken() ? MARKET_DEFAULT_EMPLOYEE_TAB : 'all'
  let lastEmployeeNav: StoreNavId = defaultEmployeeNav
  let loadGeneration = 0
  const showAdvancedFilters = ref(false)
  const bundleDownloading = ref(false)
  let suppressFilterWatch = false
  let loadItemsTimer: ReturnType<typeof setTimeout> | null = null
  const route = useRoute()
  const router = useRouter()
  const attachModId = computed(() => String(route.query.attachModId || '').trim())

  const storeNavTabs: StoreNavTab[] = [
    { id: 'all', label: '全部员工', icon: undefined, badge: '' },
    { id: 'host_foundation', label: '宿主基础员工', icon: undefined, badge: '1' },
    { id: 'office', label: '办公员工包', icon: 'office', badge: String(OFFICE_EMPLOYEE_PKG_IDS.length) },
    { id: 'office_aux', label: '办公员工附属包1', icon: 'report', badge: '' },
    { id: 'workflow', label: '工作流员工', icon: undefined, badge: '6' },
    { id: 'ai_employee', label: 'AI 员工', icon: undefined, badge: '' },
  ]

  /** 附属包角标与市场上架数一致（未上架时为 0，不再写死为 1） */
  const officeAuxNavBadge = ref('')

  const storeNavTabsDisplay = computed(() =>
    (marketType.value === 'module' ? [] : storeNavTabs).map((tab) =>
      tab.id === 'office_aux' ? { ...tab, badge: officeAuxNavBadge.value } : tab,
    ),
  )

  async function refreshOfficeAuxNavBadge() {
    try {
      const res = await api.catalog(
        '',
        'employee_pack',
        20,
        0,
        '',
        '',
        'ai_employee',
        '',
        false,
        OFFICE_AUX_PACK_1_COLLECTION,
      )
      const list = ((res.items || []) as AiStoreItem[]).filter((it) => isOfficeAuxPack1Pkg(it.pkg_id))
      officeAuxNavBadge.value = String(list.length)
    } catch {
      officeAuxNavBadge.value = ''
    }
  }

  const mainListTitle = computed(() => {
    if (marketType.value === 'module') return appliedQ.value ? `搜索模块「${appliedQ.value}」` : '业务模块'
    if (activeTheme.value === 'host_foundation') return '宿主基础能力（预装员工）'
    if (activeTheme.value === 'office') return '办公员工包'
    if (activeTheme.value === 'office_aux') return '办公员工附属包1'
    if (activeTheme.value === 'workflow') return '工作流员工'
    if (filters.materialCategory === 'ai_employee') return 'AI 员工'
    if (appliedQ.value) return `搜索「${appliedQ.value}」`
    return '全部员工'
  })

  const advancedFilterCount = computed(() => {
    let n = 0
    if (filters.industry) n++
    if (filters.licenseScope) n++
    if (filters.securityLevel) n++
    if (!isPackCollectionNav.value && filters.materialCategory) n++
    if (!isPackCollectionNav.value && filters.artifact) n++
    return n
  })

  const isPackCollectionNav = computed(
    () =>
      storeNav.value === 'office' ||
      storeNav.value === 'office_aux' ||
      storeNav.value === 'workflow' ||
      storeNav.value === 'host_foundation',
  )

  function buildPackGroups(order: EmployeePackIconKind[]) {
    const map = new Map<EmployeePackIconKind, AiStoreItem[]>()
    for (const item of items.value) {
      const kind = employeePackIconKind(item.pkg_id)
      if (!order.includes(kind)) continue
      const list = map.get(kind) || []
      list.push(item)
      map.set(kind, list)
    }
    return order.filter((k) => map.has(k)).map((kind) => ({
      kind,
      title: OFFICE_GROUP_LABELS[kind],
      items: map.get(kind) || [],
    }))
  }

  const officeGroups = computed(() => {
    if (activeTheme.value !== 'office') return []
    return buildPackGroups([...OFFICE_GROUP_ORDER])
  })

  const officeAuxGroups = computed(() => {
    if (activeTheme.value !== 'office_aux') return []
    return buildPackGroups([...OFFICE_AUX_GROUP_ORDER])
  })

  const displayGroups = computed<AiStoreDisplayGroup[]>(() => {
    if (activeTheme.value === 'office' && officeGroups.value.length) {
      return officeGroups.value.map((g) => ({
        key: g.kind,
        title: g.title,
        kind: g.kind,
        items: g.items,
      }))
    }
    if (activeTheme.value === 'office_aux' && officeAuxGroups.value.length) {
      return officeAuxGroups.value.map((g) => ({
        key: g.kind,
        title: g.title,
        kind: g.kind,
        items: g.items,
      }))
    }
    if (activeTheme.value === 'office_aux') {
      return [{ key: 'aux-flat', title: '', kind: 'report' as EmployeePackIconKind, items: items.value }]
    }
    return [{ key: 'all', title: '', kind: undefined, items: items.value }]
  })

  const routeKeyword = computed(() => typeof route.query.q === 'string' ? route.query.q.trim() : '')
  const searchQ = ref(routeKeyword.value)
  const appliedQ = ref(routeKeyword.value)
  watch(routeKeyword, keyword => {
    searchQ.value = keyword
    appliedQ.value = keyword
    scheduleLoadItems()
  })
  const facets = ref<CatalogFacets>({ industries: [], artifacts: [], material_categories: [], license_scopes: [], security_levels: [] })

  const filters = reactive({
    industry: '',
    artifact: '',
    materialCategory: '',
    licenseScope: '',
    securityLevel: '',
  })

  const facetIndustries = computed(() => facets.value.industries || [])
  const facetArtifacts = computed(() => (facets.value.artifacts || []).filter(artifact => marketType.value === 'employee' ? ['mod', 'bundle', 'employee_pack'].includes(artifact) : ['mod', 'bundle'].includes(artifact)))
  const facetMaterialCategories = computed(() => (facets.value.material_categories || []).filter(category => marketType.value === 'employee' ? category === 'ai_employee' : category === 'mod_asset'))
  const facetLicenseScopes = computed(() => facets.value.license_scopes || [])
  const _facetSecurityLevels = computed(() => facets.value.security_levels || [])

  async function loadFacets() {
    try {
      const res = await api.catalogFacets()
      facets.value = {
        industries: res.industries || [],
        artifacts: res.artifacts || [],
        material_categories: res.material_categories || [],
        license_scopes: res.license_scopes || [],
        security_levels: res.security_levels || [],
      }
    } catch {
      facets.value = { industries: [], artifacts: [], material_categories: [], license_scopes: [], security_levels: [] }
    }
  }

  async function loadItems(cacheBust = false) {
    if (loadItemsTimer) {
      clearTimeout(loadItemsTimer)
      loadItemsTimer = null
    }
    const generation = ++loadGeneration
    const type = marketType.value
    const theme = activeTheme.value
    const query = appliedQ.value
    const { artifact, industry, securityLevel, materialCategory, licenseScope } = filters
    const collection = theme === 'host_foundation' ? HOST_FOUNDATION_COLLECTION
      : theme === 'office' ? OFFICE_EMPLOYEE_COLLECTION
      : theme === 'office_aux' ? OFFICE_AUX_PACK_1_COLLECTION
      : theme === 'workflow' ? WORKFLOW_EMPLOYEE_COLLECTION : ''
    loading.value = true
    err.value = ''
    try {
      // Category filtering must happen across all server pages, not just the first mixed page.
      const pageSize = 200
      const seen = new Map<number | string, AiStoreItem>()
      for (let offset = 0; ; ) {
        const res = await api.catalog(query, artifact, pageSize, offset, industry, securityLevel,
          materialCategory || (type === 'employee' ? 'ai_employee' : 'mod_asset'), licenseScope, cacheBust, collection)
        if (generation !== loadGeneration) return
        if (!Array.isArray(res?.items) || res.ok === false) {
          throw new Error('商品目录暂时无法读取，请刷新重试')
        }
        const page = res.items as AiStoreItem[]
        const expected = res.total
        const previousCount = seen.size
        for (const item of page) {
          const id = item?.id
          if (!(typeof id === 'string' && id.trim()) && !(Number.isSafeInteger(id) && Number(id) > 0)) {
            throw new Error('商品目录缺少有效的商品编号，请刷新重试')
          }
          seen.set(id, item)
        }
        offset += page.length
        if (expected !== undefined) {
          if (!Number.isSafeInteger(expected) || expected < offset) {
            throw new Error('商品目录数量不一致，请刷新重试')
          }
          if (seen.size === expected) break
        } else if (page.length < pageSize) {
          break
        }
        if (seen.size === previousCount) {
          throw new Error('商品目录分页不完整，请刷新重试')
        }
      }
      let list = [...seen.values()].filter(item => classifyMarketItem(item) === type).map(item => ({
        ...item,
        price: Number(item.price ?? 0) || 0,
        favorite_count: Number(item.favorite_count ?? 0) || 0,
        favorited: !!item.favorited,
      }))
      if (theme === 'office') list = list.filter(item => isOfficeEmployeePkg(item.pkg_id))
      else if (theme === 'office_aux') list = list.filter(item => isOfficeAuxPack1Pkg(item.pkg_id))
      items.value = list
      total.value = list.length
      if (theme === 'office_aux') officeAuxNavBadge.value = String(list.length)
    } catch (e: unknown) {
      if (generation !== loadGeneration) return
      if (e instanceof ApiError && e.status === 429) {
        err.value = '请求过于频繁，请稍等几秒后刷新页面'
      } else {
        err.value = e instanceof ApiError ? e.message : (e as Error)?.message || String(e)
      }
      items.value = []
      total.value = 0
    } finally {
      if (generation === loadGeneration) loading.value = false
    }
  }

  function setIndustry(v: string) {
    filters.industry = v
  }

  function setArtifact(v: string) {
    filters.artifact = v
  }

  function setMaterialCategory(v: string) {
    filters.materialCategory = v
  }

  function setLicenseScope(v: string) {
    filters.licenseScope = v
  }

  function setSecurityLevel(v: string) {
    filters.securityLevel = v
  }

  function applyFilters() {
    appliedQ.value = searchQ.value.trim()
    loadItems()
  }

  function resetFilters() {
    suppressFilterWatch = true
    searchQ.value = ''
    appliedQ.value = ''
    filters.industry = ''
    filters.licenseScope = ''
    filters.securityLevel = ''
    // Clearing filters must not jump to a different primary category.
    setStoreNav(storeNav.value, false, true)
    suppressFilterWatch = false
  }

  function setMarketType(value: unknown) {
    if (value !== 'module' && value !== 'employee') return
    if (value === marketType.value) return
    setStoreNav(value === 'module' ? 'industry_mod' : lastEmployeeNav)
  }

  function setStoreNav(id: StoreNavId, syncRoute = true, force = false) {
    if (storeNav.value === id && !force) return
    suppressFilterWatch = true
    const type: MarketType = id === 'industry_mod' ? 'module' : 'employee'
    marketType.value = type
    storeNav.value = id
    if (type === 'employee') lastEmployeeNav = id
    activeTheme.value = id === 'host_foundation' || id === 'office' || id === 'office_aux' || id === 'workflow' ? id : ''
    filters.materialCategory = activeTheme.value || id === 'ai_employee' ? 'ai_employee' : ''
    filters.artifact = activeTheme.value && id !== 'workflow' ? 'employee_pack' : id === 'workflow' ? 'mod' : ''
    items.value = []
    total.value = 0
    scheduleLoadItems()
    suppressFilterWatch = false
    if (syncRoute) {
      const query = { ...route.query }
      delete query.collection
      delete query.tab
      void router.replace({ query: { ...query, type, nav: id } })
    }
  }

  function scheduleLoadItems(cacheBust = false) {
    // Invalidate an older in-flight result immediately, before the debounce fires.
    ++loadGeneration
    loading.value = true
    if (loadItemsTimer) clearTimeout(loadItemsTimer)
    loadItemsTimer = setTimeout(() => {
      loadItemsTimer = null
      void loadItems(cacheBust)
    }, 80)
  }

  function _selectOfficeTheme() {
    setStoreNav('office')
  }

  function _clearTheme() {
    setStoreNav('all')
  }

  watch(
    () => [filters.industry, filters.artifact, filters.materialCategory, filters.licenseScope, filters.securityLevel],
    () => {
      if (suppressFilterWatch) return
      scheduleLoadItems()
    },
  )

  function navFromRoute(): StoreNavId {
    const hint = String(route.query.nav || route.query.tab || route.query.collection || '').trim()
    if (route.query.type === 'module' || hint === 'industry_mod') return 'industry_mod'
    if (['office_aux', 'office_aux_2', OFFICE_AUX_PACK_1_COLLECTION, 'office_employee_aux_pack_2'].includes(hint)) return 'office_aux'
    if (hint === 'office' || hint === OFFICE_EMPLOYEE_COLLECTION) return 'office'
    if (hint === 'workflow' || hint === WORKFLOW_EMPLOYEE_COLLECTION) return 'workflow'
    if (hint === 'host_foundation' || hint === HOST_FOUNDATION_COLLECTION) return 'host_foundation'
    if (hint === 'ai_employee') return 'ai_employee'
    if (hint === 'all' || attachModId.value) return 'all'
    return defaultEmployeeNav
  }

  watch(() => [route.query.type, route.query.nav, route.query.tab, route.query.collection], () => {
    setStoreNav(navFromRoute(), false)
  })

  onMounted(async () => {
    const nav = navFromRoute()
    // Keep the visible tab, filters and request collection aligned for signed-in defaults too.
    setStoreNav(nav, false, true)
    void loadItems()
    await loadFacets()
    void refreshOfficeAuxNavBadge()
  })

  onBeforeUnmount(() => {
    ++loadGeneration
    if (loadItemsTimer) clearTimeout(loadItemsTimer)
  })

  return {
    marketType,
    setMarketType,
    loading,
    err,
    items,
    total,
    activeTheme,
    storeNav,
    showAdvancedFilters,
    bundleDownloading,
    attachModId,
    storeNavTabs,
    officeAuxNavBadge,
    storeNavTabsDisplay,
    refreshOfficeAuxNavBadge,
    mainListTitle,
    advancedFilterCount,
    isPackCollectionNav,
    officeGroups,
    officeAuxGroups,
    displayGroups,
    searchQ,
    appliedQ,
    facets,
    facetIndustries,
    facetArtifacts,
    facetMaterialCategories,
    facetLicenseScopes,
    _facetSecurityLevels,
    filters,
    route,
    router,
    loadFacets,
    loadItems,
    setIndustry,
    setArtifact,
    setMaterialCategory,
    setLicenseScope,
    setSecurityLevel,
    applyFilters,
    resetFilters,
    setStoreNav,
    scheduleLoadItems,
    _selectOfficeTheme,
    _clearTheme,
  }
}
