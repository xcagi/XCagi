import { describe, expect, it } from 'vitest'
import { classifyMarketItem } from '../../../../../../xc/frontend/src/constants/marketCatalogClassification'
import { MOD_STORE_MARKET_TYPES } from '../../../../../../xc/frontend/src/constants/modStoreNavigation'

describe('public market uses the desktop category contract', () => {
  it('exposes exactly two primary types', () => {
    expect(MOD_STORE_MARKET_TYPES.map(option => option.value)).toEqual(['module', 'employee'])
  })
  it.each([
    [{ id: 10, pkg_id: 'inventory-mod', artifact: 'mod' }, 'module'],
    [{ id: 11, pkg_id: 'chart-pie-employee', artifact: 'mod' }, 'employee'],
    [{ id: 12, pkg_id: 'xcagi-workflow-employee-label-print', artifact: 'mod' }, 'employee'],
    [{ id: 13, pkg_id: 'custom-workflow', artifact: 'mod', material_category: 'ai_employee' }, 'employee'],
    [{ id: 14, pkg_id: 'custom-employee', artifact: 'employee_pack', store_collection: 'industry_mod' }, 'employee'],
    [{ id: 15, pkg_id: 'xcagi-planner-bridge', artifact: 'mod' }, null],
    [{ id: 16, pkg_id: 'template', artifact: 'workflow_template' }, null],
    [{ id: 17, pkg_id: 'some-mod', artifact: 'mod', product_type: 'employee' }, 'employee'],
    [{ id: 18, pkg_id: 'some-mod', artifact: 'mod', product_type: null }, null],
    [{ id: 19, pkg_id: 'surface', artifact: 'surface', product_type: 'module' }, null],
  ] as const)('classifies %j as %s', (row, type) => {
    expect(classifyMarketItem(row)).toBe(type)
  })
})
