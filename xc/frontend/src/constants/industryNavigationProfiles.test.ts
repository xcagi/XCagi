import { describe, expect, it } from 'vitest'
import { ONBOARDING_INDUSTRY_CATEGORIES, ONBOARDING_INDUSTRY_OPTIONS } from './onboardingIndustryCatalog'
import {
  INDUSTRY_NAVIGATION_PROFILES,
  resolveIndustryNavigationLabel,
  resolveIndustryNavigationProfile,
} from './industryNavigationProfiles'

describe('industry navigation profiles', () => {
  it('provides exactly one real sidebar skeleton for every top-level category', () => {
    expect(Object.keys(INDUSTRY_NAVIGATION_PROFILES)).toHaveLength(9)
    expect(Object.keys(INDUSTRY_NAVIGATION_PROFILES).sort()).toEqual(
      ONBOARDING_INDUSTRY_CATEGORIES.map((item) => item.id).sort(),
    )
    for (const profile of Object.values(INDUSTRY_NAVIGATION_PROFILES)) {
      expect(profile.businessMenuKeys.length).toBeGreaterThanOrEqual(5)
      expect(new Set(profile.businessMenuKeys).size).toBe(profile.businessMenuKeys.length)
      expect(profile.businessMenuKeys).toContain('template-preview')
      expect(profile.previewMenuKeys).toContain('template-preview')
      expect(profile.deferredCapabilities.length).toBeGreaterThan(0)
    }
  })

  it('resolves every onboarding direction through its category skeleton', () => {
    for (const option of ONBOARDING_INDUSTRY_OPTIONS) {
      const resolved = resolveIndustryNavigationProfile(option.id)
      expect(resolved.categoryId).toBe(option.categoryId)
      expect(resolved.businessMenuKeys).toContain('template-preview')
      expect(resolved.previewMenuKeys).toContain('template-preview')
    }
  })

  it('keeps unavailable concepts out of real menu keys', () => {
    const manufacturing = resolveIndustryNavigationProfile('制造业')
    expect(manufacturing.businessMenuKeys).toEqual(
      expect.arrayContaining(['products', 'materials', 'inventory', 'orders', 'shipment-records']),
    )
    expect(manufacturing.deferredCapabilities).toEqual(expect.arrayContaining(['生产工单', '质检', 'BOM']))
    expect(manufacturing.businessMenuKeys).not.toEqual(expect.arrayContaining(['quality', 'bom', 'production-orders']))

    const software = resolveIndustryNavigationProfile('软件信息')
    expect(software.previewMenuKeys).toEqual(
      expect.arrayContaining(['customers', 'products', 'orders', 'shipment-records', 'persy-knowledge']),
    )
    expect(software.deferredCapabilities).toEqual(expect.arrayContaining(['项目管理', '合同管理']))
    expect(resolveIndustryNavigationLabel('软件信息', 'orders')).toBe('服务订单')
  })

  it('applies coating and attendance fine-grained overrides without mutating category defaults', () => {
    const coating = resolveIndustryNavigationProfile('涂料')
    expect(coating.menuLabels.materials).toBe('原材料仓库')
    expect(coating.menuLabels.print).toBe('标签打印')
    expect(coating.businessMenuKeys).toContain('template-preview')
    expect(coating.previewMenuKeys).toContain('template-preview')
    expect(coating.deferredCapabilities).toContain('批次质检')

    const attendance = resolveIndustryNavigationProfile('考勤')
    expect(attendance.menuLabels.products).toBe('人员管理')
    expect(attendance.businessMenuKeys).not.toContain('inventory')
    expect(attendance.businessMenuKeys).toContain('template-preview')
    expect(attendance.previewMenuKeys).toContain('template-preview')

    for (const industryId of ['餐饮', '物流', '饰品包装', '涂料', '考勤']) {
      const resolved = resolveIndustryNavigationProfile(industryId)
      expect(resolved.businessMenuKeys).toEqual(expect.arrayContaining(['template-preview', 'approval-hub']))
      expect(resolved.previewMenuKeys).toContain('template-preview')
    }

    expect(INDUSTRY_NAVIGATION_PROFILES.manufacturing.menuLabels.materials).toBe('物料管理')
  })

  it('keeps six consumer-service industries distinct without exposing unsupported modules', () => {
    const cases = [
      { id: '餐饮', product: '菜品与食材目录', deferred: ['点餐', '桌台管理', '厨房出餐', '食材批次与领用', '门店收银'] },
      { id: '酒店', product: '住宿服务项目', deferred: ['房态管理', '客房预订', '入住登记', '退房办理', '客房清洁与维护'] },
      { id: '旅游文体', product: '文旅文体服务目录', deferred: ['门票与核销', '活动管理', '场地管理', '会员管理', '场地与活动预约'] },
      { id: '生活服务', product: '居民服务项目', deferred: ['服务预约', '服务工单', '服务派工', '服务履约', '服务结算'] },
      { id: '美容健康', product: '美容服务项目', deferred: ['预约管理', '会员管理', '次卡发行与核销', '服务项目执行', '耗材领用与成本'] },
      { id: '家政', product: '家政服务项目', deferred: ['服务人员档案', '服务派单', '人员排班', '上门服务履约', '服务评价'] },
    ]
    for (const item of cases) {
      const resolved = resolveIndustryNavigationProfile(item.id)
      expect(resolved.id).toBe(item.id)
      expect(resolved.categoryId).toBe('consumer-services')
      expect(resolved.menuLabels.products).toBe(item.product)
      expect(resolved.menuLabels.orders).toBe('销售订单')
      expect(resolved.deferredCapabilities).toEqual(item.deferred)
      expect(resolved.businessMenuKeys).toEqual(expect.arrayContaining(['products', 'customers', 'orders', 'approval-hub', 'template-preview']))
      for (const capability of item.deferred) {
        expect(resolved.businessMenuKeys.map(key => resolved.menuLabels[key])).not.toContain(capability)
        expect(resolved.previewMenuKeys.map(key => resolved.menuLabels[key])).not.toContain(capability)
      }
    }
    expect(resolveIndustryNavigationProfile('餐饮').businessMenuKeys).toContain('inventory')
    expect(resolveIndustryNavigationProfile('美容健康').businessMenuKeys).toContain('purchase')
    expect(resolveIndustryNavigationProfile('酒店').businessMenuKeys).not.toContain('shipment-records')
    expect(resolveIndustryNavigationProfile('家政').businessMenuKeys).not.toContain('shipment-records')
    expect(INDUSTRY_NAVIGATION_PROFILES['consumer-services'].deferredCapabilities).toEqual(['门店管理', '预约排班', '会员体系'])
  })

})
