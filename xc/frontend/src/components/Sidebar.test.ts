import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import Sidebar from './Sidebar.vue'
import { useAccountProfileStore } from '@/stores/accountProfile'
import { useIndustryStore } from '@/stores/industry'
import { useModsStore } from '@/stores/mods'

const api = vi.hoisted(() => ({
  getCurrentEntitlementsSyncStatus: vi.fn(),
  pullSync: vi.fn(),
  checkDeployUpdates: vi.fn(),
}))
vi.mock('@/constants/adminOperatorNav', async () => await import('../../../admin-console/src/constants/adminOperatorNav'))
vi.mock('@/api/xcmaxAdmin', () => ({ xcmaxAdminApi: api }))

let wrapper: VueWrapper | undefined
beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-10-07T12:00:00Z'))
  localStorage.clear()
  sessionStorage.clear()
  setActivePinia(createPinia())
  const account = useAccountProfileStore()
  account.loaded = true
  account.companyBrand = 'SUNBIRD'
  account.marketUserId = 29
  account.tenantId = 1
  account.localUserId = 2
  vi.spyOn(useIndustryStore(), 'initialize').mockResolvedValue(undefined)
  useModsStore().isLoaded = true
  api.getCurrentEntitlementsSyncStatus.mockReset().mockResolvedValue({ data: { has_snapshot: true, snapshot: { username: 'SUNBIRD' } } })
  api.pullSync.mockReset()
  api.checkDeployUpdates.mockReset()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ status: 'healthy', version: '1.0.0.5' }) }))
})
afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
})
async function openSidebar(activeView = 'chat') {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', name: 'chat', component: { template: '<div />' } }] })
  await router.push('/')
  await router.isReady()
  wrapper = mount(Sidebar, { props: { activeView }, attachTo: document.body, global: { plugins: [router], stubs: { DesktopAppUpdatePrompt: true } } })
  await flushPromises()
  return wrapper
}

describe('Sidebar customer navigation and runtime status', () => {
  it('shows the current customer and installed version without reading administrator deployment data', async () => {
    const view = await openSidebar()
    expect(view.find('.sidebar-brand-text').text()).toContain('SUNBIRD')
    expect(view.text()).toContain('v1.0.0.5')
    expect(api.checkDeployUpdates).not.toHaveBeenCalled()
    expect(api.pullSync).not.toHaveBeenCalled()
    const health = view.get('.runtime-health-button')
    expect(health.get('time').attributes('datetime')).toBe('2026-10-07T12:00:00.000Z')
    expect(health.text()).toContain('最近检测')
    expect(health.attributes('aria-label')).toContain('最近检测')
    expect(health.attributes('title')).toContain('2026')
  })

  it('routes settings from the visible button and suppresses rapid duplicate selections', async () => {
    const view = await openSidebar()
    const settings = view.get('button[data-view="settings"]')
    await settings.trigger('click')
    await settings.trigger('click')
    expect(view.emitted('change-view')).toEqual([['settings']])
    vi.advanceTimersByTime(81)
    await settings.trigger('click')
    expect(view.emitted('change-view')).toHaveLength(2)
    await view.setProps({ activeView: 'settings' })
    expect(settings.attributes('aria-current')).toBe('page')
  })

  it('lets the runtime status open settings and keeps unavailable health distinct from normal service', async () => {
    vi.mocked(fetch).mockRejectedValue(new Error('offline'))
    const view = await openSidebar()
    const health = view.get('.runtime-health-button')
    expect(health.get('[role="status"]').text()).not.toBe('系统正常')
    expect(health.get('time').attributes('datetime')).toBe('2026-10-07T12:00:00.000Z')
    await health.trigger('click')
    expect(view.emitted('change-view')).toEqual([['settings']])
  })

  it('retains a usable brand image when each startup asset fails', async () => {
    const view = await openSidebar()
    const image = view.get('.sidebar-brand-logo')
    for (const suffix of ['xc-logo-text.jpg', 'xc-logo-base.jpg', 'vite.svg', 'vite.svg']) {
      await image.trigger('error')
      expect(image.attributes('src')).toContain(suffix)
    }
  })

  it('supports keyboard navigation between actual visible menu buttons', async () => {
    const view = await openSidebar()
    const buttons = view.findAll('nav button.menu-item[data-view]')
    expect(buttons.length).toBeGreaterThan(1)
    await buttons[0].trigger('keydown', { key: 'End' })
    expect(document.activeElement).toBe(buttons.at(-1)?.element)
    await buttons.at(-1)!.trigger('keydown', { key: 'Home' })
    expect(document.activeElement).toBe(buttons[0].element)
    await buttons[0].trigger('keydown', { key: 'ArrowDown' })
    expect(document.activeElement).toBe(buttons[1].element)
    await buttons[1].trigger('keydown', { key: 'ArrowUp' })
    expect(document.activeElement).toBe(buttons[0].element)
  })

  it('polls local entitlement snapshots and stops polling when the customer leaves the view', async () => {
    const view = await openSidebar()
    expect(api.getCurrentEntitlementsSyncStatus).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(30_000)
    expect(api.getCurrentEntitlementsSyncStatus).toHaveBeenCalledTimes(2)
    expect(api.pullSync).not.toHaveBeenCalled()
    view.unmount()
    wrapper = undefined
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.getCurrentEntitlementsSyncStatus).toHaveBeenCalledTimes(2)
  })
})

it('expands a selected child route and routes parent and leaf clicks through the visible navigation', async () => {
  const view = await openSidebar('workflow-employee-space')
  const parent = view.get('button[data-view="employee-workflow"]')
  const child = view.get('button[data-view="workflow-employee-space"]')
  expect(parent.attributes('aria-expanded')).toBe('true')
  expect(parent.classes()).toContain('active'); expect(child.attributes('aria-current')).toBe('page')
  await parent.trigger('click'); await child.trigger('click')
  expect(view.emitted('change-view')).toEqual([['employee-workflow'], ['workflow-employee-space']])
  await view.setProps({ activeView: 'chat' }); await view.get('button[data-view="chat"]').trigger('click')
  expect(view.emitted('change-view')!.at(-1)).toEqual(['chat'])
  await view.get('button[data-view="chat"]').trigger('keydown', { key: 'Tab' })
  expect(view.emitted('change-view')).toHaveLength(3)
})

describe('administrator navigation areas', () => {
  it('opens the current area, preserves nested route keys and offers six primary entries', async () => {
    vi.stubEnv('VITE_XCMAX_ADMIN_CONSOLE', '1')
    const account = useAccountProfileStore()
    account.accountKind = 'admin'
    account.marketIsAdmin = true
    account.tenantId = null
    const view = await openSidebar('workflow-employee-space')
    const nav = view.get('nav[aria-label="主导航"]')
    const sections = nav.findAll('button.sidebar-section-toggle')
    const chat = nav.get('button[data-view="chat"]')
    expect([chat.text(), ...sections.map(button => button.text())]).toEqual(['小X对话', '经营', '工单', '工程', '交付', '系统'])
    expect(sections.map(button => button.attributes('aria-expanded'))).toEqual(['false', 'false', 'true', 'false', 'false'])
    await nav.get('button[data-view="workflow-employee-space"]').trigger('click')
    expect(view.emitted('change-view')?.at(-1)).toEqual(['workflow-employee-space'])
    await sections[2].trigger('click')
    expect(nav.find('button[data-view="workflow-employee-space"]').exists()).toBe(false)

    await view.setProps({ activeView: 'customer-service-tickets' })
    expect(sections[1].attributes('aria-expanded')).toBe('true')
    const ticketButton = nav.get('button[data-view="customer-service-tickets"]')
    expect(ticketButton.attributes('aria-current')).toBe('page')
    await ticketButton.trigger('click')
    expect(view.emitted('change-view')?.at(-1)).toEqual(['customer-service-tickets'])
    await chat.trigger('keydown', { key: 'End' })
    expect(document.activeElement).toBe(sections[4].element)
    await sections[4].trigger('click')
    await nav.get('button[data-view="settings"]').trigger('click')
    expect(view.emitted('change-view')?.at(-1)).toEqual(['settings'])
    expect(view.findAll('button[data-view="settings"]')).toHaveLength(1)
  })

  it('keeps an account without administrator access in its original navigation', async () => {
    vi.stubEnv('VITE_XCMAX_ADMIN_CONSOLE', '1')
    const view = await openSidebar()
    expect(view.find('.sidebar-section-toggle').exists()).toBe(false)
    expect(view.find('button[data-view="xcmax-admin"]').exists()).toBe(false)
    expect(view.get('.sidebar-menu-bottom button').attributes('data-view')).toBe('settings')
  })
})
