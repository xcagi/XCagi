import { OFFICE_EMPLOYEE_PKG_IDS, OFFICE_AUX_PACK_1_PKG_IDS } from './officeEmployeePack'
import { STORE_COLLECTION_OFFICE_EMPLOYEE, STORE_COLLECTION_OFFICE_AUX, STORE_COLLECTION_WORKFLOW_EMPLOYEE, STORE_COLLECTION_HOST_FOUNDATION, STORE_COLLECTION_INDUSTRY_MOD } from './marketCatalogClassification'

export const MOD_STORE_ROUTE = { name: 'mod-store', title: 'AI 市场' } as const
export const MARKET_DEFAULT_EMPLOYEE_TAB = 'host_foundation' as const
export const MOD_STORE_EMPLOYEE_OPTION = { label: '员工', value: 'employee' } as const

export const MOD_STORE_MARKET_TYPES = [{ label: '模块', value: 'module' }, MOD_STORE_EMPLOYEE_OPTION] as const

export interface MarketNavTab { id: string; label: string; icon: string }
export interface MarketFeaturedPack { tab: string; label: string; description: string; icon: string; total?: number; installed?: number }
export const MARKET_NAV_TABS: MarketNavTab[] = [
  { id: 'all', label: '全部员工', icon: 'fa-th-large' },
  { id: 'host_foundation', label: '宿主基础员工', icon: 'fa-cubes' },
  { id: 'office', label: '办公员工包', icon: 'fa-file-text-o' },
  { id: 'office_aux', label: '办公员工附属包1', icon: 'fa-bar-chart' },
  { id: 'workflow', label: '工作流员工', icon: 'fa-users' },
  { id: 'ai_employee', label: 'AI 员工', icon: 'fa-user-circle' },
  { id: 'industry_mod', label: '行业扩展', icon: 'fa-industry' },
  { id: 'installed', label: '已安装', icon: 'fa-check-circle' },
]
export const MARKET_HOT_KEYWORDS = ['生产日报', 'BOM', '8D', 'SPC', 'OEE', '隐患', 'ISO9001', '供应商']
export const MARKET_FEATURED_PACKS = [
  { tab: 'office', label: '办公员工包', description: 'Excel / CSV / PDF / PPT / Word 读取与生成', icon: 'fa-file-text-o', collection: STORE_COLLECTION_OFFICE_EMPLOYEE, expected: OFFICE_EMPLOYEE_PKG_IDS.length },
  { tab: 'office_aux', label: '办公员工附属包1', description: '量化报告与可视化图表', icon: 'fa-bar-chart', collection: STORE_COLLECTION_OFFICE_AUX, expected: OFFICE_AUX_PACK_1_PKG_IDS.length },
  { tab: 'workflow', label: '工作流员工', description: '按业务流程编排的执行员工', icon: 'fa-users', collection: STORE_COLLECTION_WORKFLOW_EMPLOYEE, expected: 0 },
]
const COLLECTION_PRESENTATION: Record<string, { icon: string; label: string }> = {
  [STORE_COLLECTION_HOST_FOUNDATION]: { icon: 'fa-cubes', label: '宿主基础员工' },
  [STORE_COLLECTION_OFFICE_EMPLOYEE]: { icon: 'fa-file-text-o', label: '办公员工包' },
  [STORE_COLLECTION_OFFICE_AUX]: { icon: 'fa-bar-chart', label: '办公附属包1' },
  [STORE_COLLECTION_WORKFLOW_EMPLOYEE]: { icon: 'fa-users', label: '工作流员工' },
  [STORE_COLLECTION_INDUSTRY_MOD]: { icon: 'fa-industry', label: '行业扩展' },
}
export function marketCollectionIcon(collection: string, fallback = 'fa fa-puzzle-piece') { return COLLECTION_PRESENTATION[collection] ? 'fa ' + COLLECTION_PRESENTATION[collection].icon : fallback }
export function marketCollectionLabel(collection: string) { return COLLECTION_PRESENTATION[collection]?.label || '' }
