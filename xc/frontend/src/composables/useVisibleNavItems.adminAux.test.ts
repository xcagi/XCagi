import { describe, expect, it } from 'vitest'
import { ADMIN_OPERATOR_AUX_MENU_ITEMS } from '../../../admin-console/src/constants/adminOperatorNav'
import { mergeSidebarMenuItems } from '@/utils/mergeSidebarMenuItems'
import { ADMIN_HOST_ROUTE_RECORDS } from '../../../admin-console/src/adminHostRoutes'

describe('admin operator aux sidebar', () => {
  it('uses the existing 客来来 entry without introducing a second key', () => {
    const entries = ADMIN_OPERATOR_AUX_MENU_ITEMS.filter(item => item.key === 'data-sources' || item.name === '客来来')
    expect(entries).toEqual([{ key: 'data-sources', name: '客来来', iconClass: 'fa-comments' }])
  })

  it('retains the old automation-policy URL as a redirect, not a second page', () => {
    const route = ADMIN_HOST_ROUTE_RECORDS.find(item => item.name === 'automation-policy')!
    expect(route.redirect).toEqual({ name: 'xcmax-admin', query: { tab: 'automation-policy' } })
    expect(route).not.toHaveProperty('component')
  })

  it('keeps internal-customer-service out of admin aux catalog', () => {
    const keys = ADMIN_OPERATOR_AUX_MENU_ITEMS.map((m) => m.key)
    expect(keys).not.toContain('internal-customer-service')
  })

  it('keeps im as the admin information entry', () => {
    const item = ADMIN_OPERATOR_AUX_MENU_ITEMS.find((m) => m.key === 'im')
    expect(item?.name).toBe('信息')
  })

  it('does not flatten employee-workflow children into admin aux trailing', () => {
    const keys = ADMIN_OPERATOR_AUX_MENU_ITEMS.map((m) => m.key)
    expect(keys).not.toContain('other-tools')
    expect(keys).not.toContain('workflow-employee-space')
    expect(keys).not.toContain('workflow-visualization')
  })

  it('does not merge internal customer service into admin aux trailing', () => {
    const merged = mergeSidebarMenuItems(
      [
        { key: 'xcmax-admin', name: '服务器后台总览', iconClass: 'fa-dashboard' },
        { key: 'chat', name: '智能对话', iconClass: 'fa-comments-o' },
      ],
      [
        {
          key: 'mod-internal-customer-service',
          name: '内部客服',
          iconClass: 'fa-headphones',
          modId: 'xcagi-customer-service-bridge',
          path: '/mod/xcagi-customer-service-bridge/internal-customer-service',
        },
      ],
      [],
      ADMIN_OPERATOR_AUX_MENU_ITEMS.map((item) => ({ ...item })),
      ['xcagi-customer-service-bridge'],
      '',
    )
    expect(merged.map((m) => m.key)).not.toContain('internal-customer-service')
    expect(merged.map((m) => m.key)).not.toContain('mod-internal-customer-service')
  })
})
