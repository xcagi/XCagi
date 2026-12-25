// Canonical package taxonomy for desktop and public market. No host, router or network dependencies.
import { isOfficeEmployeePkg, isOfficeAuxPack1Pkg } from './officeEmployeePack'

export type MarketType = 'module' | 'employee'
export interface MarketCatalogRow {
  id?: string | number
  pkg_id?: string
  artifact?: string
  product_type?: MarketType | null
  material_category?: string
  mod_category?: string
  mod_category_label?: string
  store_collection?: string
  config?: { host_foundation_pack?: boolean }
}

export type ModCategory = 'system' | 'industry' | 'base' | 'custom'
export const MOD_CATEGORY_LABELS: Record<ModCategory, string> = {
  system: '系统mod',
  industry: '行业mod',
  base: '基础mod',
  custom: '定制mod',
}
export const MOD_CATEGORY_TABS: Array<{ id: '' | ModCategory; label: string; icon: string }> = [
  { id: '', label: '全部模块', icon: 'fa-th-large' },
  { id: 'system', label: '系统mod', icon: 'fa-cubes' },
  { id: 'industry', label: '行业mod', icon: 'fa-industry' },
  { id: 'base', label: '基础mod', icon: 'fa-puzzle-piece' },
  { id: 'custom', label: '定制mod', icon: 'fa-wrench' },
]
const SYSTEM_MOD_IDS = new Set([
  'attendance-industry', 'xcagi-bi', 'xcagi-crm', 'xcagi-crm-after-sales',
  'xcagi-crm-sales-planning', 'xcagi-fms', 'xcagi-hrm', 'xcagi-mes',
  'xcagi-oa', 'xcagi-pms', 'xcagi-qms', 'xcagi-scm', 'xcagi-tms', 'xcagi-wms',
])
const BASE_MOD_IDS = new Set([
  'kellai', 'x-live-studio', 'xcagi-data-key-audit', 'xcagi-employee-maker',
  'xcagi-long-recorder', 'xcagi-module-maker', 'xcagi-planner-excel-tools',
])
const CUSTOM_MOD_IDS = new Set(['sunbird-attendance-custom', 'sz-qsm-pro', 'taiyangniao-pro'])

/** Resolve the four module categories; explicit API value wins over legacy package-id rules. */
export function resolveModCategory(row?: MarketCatalogRow | null): ModCategory | '' {
  if (!row) return ''
  const explicit = String(row.mod_category || '').trim().toLowerCase()
  if (explicit in MOD_CATEGORY_LABELS) return explicit as ModCategory
  const artifact = String(row.artifact || 'mod').trim().toLowerCase()
  if (artifact !== 'mod') return ''
  const id = packageId(row).toLowerCase()
  if (!id) return ''
  if (SYSTEM_MOD_IDS.has(id)) return 'system'
  if (CUSTOM_MOD_IDS.has(id) || id.includes('-custom') || id.endsWith('-pro')) return 'custom'
  if (BASE_MOD_IDS.has(id) || id.endsWith('-bridge') || id.endsWith('-tool') || id.endsWith('-tools')) return 'base'
  if (id.endsWith('-industry')) return 'industry'
  return 'system'
}

export function modCategoryLabel(row?: MarketCatalogRow | null): string {
  const category = resolveModCategory(row)
  return category ? MOD_CATEGORY_LABELS[category] : ''
}

export const HOST_FOUNDATION_EMPLOYEE_PACK_ID = 'xcagi-host-foundation-employee'
export const STORE_COLLECTION_HOST_FOUNDATION = 'host_foundation'
export const STORE_COLLECTION_WORKFLOW_EMPLOYEE = 'workflow_employee'
export const STORE_COLLECTION_OFFICE_EMPLOYEE = 'office_employee_pack'
export const STORE_COLLECTION_OFFICE_AUX = 'office_employee_aux_pack_1'
export const STORE_COLLECTION_INDUSTRY_MOD = 'industry_mod'
export const AUX_EMPLOYEE_PACK_MOD_IDS = ['lan-gate-ai-employee'] as const

export function isHostFoundationEmployeePackId(id: string): boolean {
  return String(id || '').trim() === HOST_FOUNDATION_EMPLOYEE_PACK_ID
}

export function isAuxEmployeePackModId(id: string): boolean {
  return (AUX_EMPLOYEE_PACK_MOD_IDS as readonly string[]).includes(String(id || '').trim())
}

export function isEmployeePackListingModId(modId: string): boolean {
  const id = String(modId || '').trim()
  return !!id && (isHostFoundationEmployeePackId(id) || isAuxEmployeePackModId(id) ||
    /-(?:generate|full-read)-employee$/.test(id) ||
    (/^(csv|excel|pdf|ppt|word)-/.test(id) && id.endsWith('-employee')))
}

export function isHostBridgeModId(modId: string): boolean {
  const id = String(modId || '').trim()
  return (id.startsWith('xcagi-') && id.endsWith('-bridge')) ||
    id === 'xcagi-core-workflow-employees' || id === 'xcagi-planner-excel-tools'
}

function packageId(row: MarketCatalogRow): string {
  // The web catalog's numeric id identifies a sale, not a package.
  return String(row.pkg_id || (typeof row.id === 'string' ? row.id : '') || '').trim()
}

export function resolveMarketCollection(
  row: MarketCatalogRow,
  isWorkflowEmployee: (id: string) => boolean = id => /^xcagi-workflow-employee-/.test(id),
): string {
  const id = packageId(row)
  // 预装员工包以 ID 为准，避免远端错误 store_collection 把它落到工作流员工。
  if (isHostFoundationEmployeePackId(id)) return STORE_COLLECTION_HOST_FOUNDATION
  const explicit = String(row.store_collection || '').trim()
  if (explicit) return explicit
  const artifact = String(row.artifact || '').trim().toLowerCase()
  if (artifact === 'employee_pack') {
    return row.config?.host_foundation_pack ? STORE_COLLECTION_HOST_FOUNDATION : STORE_COLLECTION_WORKFLOW_EMPLOYEE
  }
  if (isOfficeEmployeePkg(id)) return STORE_COLLECTION_OFFICE_EMPLOYEE
  if (isOfficeAuxPack1Pkg(id)) return STORE_COLLECTION_OFFICE_AUX
  if (isWorkflowEmployee(id)) return STORE_COLLECTION_WORKFLOW_EMPLOYEE
  if (isHostBridgeModId(id)) return ''
  return STORE_COLLECTION_INDUSTRY_MOD
}

/** Only installable packages belong to the two package categories. */
export function classifyMarketItem(row?: MarketCatalogRow | null, resolvedCollection?: string): MarketType | null {
  if (!row) return null
  const artifact = String(row.artifact || '').trim().toLowerCase()
  if (!['', 'mod', 'bundle', 'employee_pack'].includes(artifact)) return null
  if (isHostBridgeModId(packageId(row))) return null
  if (row.product_type !== undefined) return row.product_type === 'module' || row.product_type === 'employee' ? row.product_type : null
  if (artifact === 'employee_pack') return 'employee'
  const collection = resolvedCollection ?? resolveMarketCollection(row)
  if (!collection) return null
  if ([STORE_COLLECTION_HOST_FOUNDATION, STORE_COLLECTION_OFFICE_EMPLOYEE, STORE_COLLECTION_OFFICE_AUX,
    STORE_COLLECTION_WORKFLOW_EMPLOYEE].includes(collection) || isEmployeePackListingModId(packageId(row)) ||
    String(row.material_category || '').trim().toLowerCase() === 'ai_employee') return 'employee'
  return collection === STORE_COLLECTION_INDUSTRY_MOD ? 'module' : null
}
