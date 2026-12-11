import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Component } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { withAdminPage } from './adminPage'

let root: VueWrapper | undefined
afterEach(() => {
  root?.unmount()
  vi.useRealTimers()
})

type PageModule = { default: Component }

async function setup(load: () => Promise<PageModule>) {
  const router = createRouter({
    history: createMemoryHistory('/admin/'),
    routes: [
      { path: '/', component: { template: '<div>首页</div>' } },
      withAdminPage({ path: '/market-overview', component: load, meta: { title: '市场总览' } }),
      withAdminPage({ path: '/duty-roster-graph', component: async () => ({ default: { template: '<div>员工图谱</div>' } }) }),
    ],
  })
  await router.push('/')
  root = mount(RouterView, { global: { plugins: [router] } })
  return router
}

describe('admin lazy page outlet', () => {
  it('commits the address while loading, then lets the next destination win over a late import', async () => {
    let finish!: (result: PageModule) => void
    const router = await setup(() => new Promise(resolve => { finish = resolve }))
    await router.push('/market-overview?tab=teams#team')
    expect(router.currentRoute.value.fullPath).toBe('/market-overview?tab=teams#team')
    expect(root!.text()).toContain('正在打开市场总览')
    await router.push('/duty-roster-graph')
    finish({ default: { template: '<div>old</div>' } })
    await flushPromises()
    expect(root!.text()).toBe('员工图谱')
  })

  it.each(['stalled', 'failed'])('offers recovery on a %s import without blocking other routes', async state => {
    vi.useFakeTimers()
    const router = await setup(() => state === 'stalled' ? new Promise(() => {}) : Promise.reject(new Error('unavailable')))
    await router.push('/market-overview')
    await vi.advanceTimersByTimeAsync(12_000)
    expect(root!.text()).toContain('刷新页面')
    expect(root!.text()).not.toContain('页面加载中')
    await router.push('/duty-roster-graph')
    await vi.advanceTimersByTimeAsync(0)
    expect(root!.text()).toBe('员工图谱')
  })

  it('does not request a protected page before the guard allows navigation', async () => {
    const load = vi.fn(() => new Promise<PageModule>(() => {}))
    const router = await setup(load)
    router.beforeEach(() => false)
    await router.push('/market-overview')
    expect(load).not.toHaveBeenCalled()
    expect(root!.text()).toBe('首页')
  })

  it('retries a stalled page in place and ignores the first import arriving late', async () => {
    vi.useFakeTimers()
    let finish!: (result: PageModule) => void
    const load = vi.fn<() => Promise<PageModule>>()
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
      .mockResolvedValueOnce({ default: { template: '<div>新页面</div>' } })
    const router = await setup(load)
    await router.push('/market-overview?tab=teams')
    await vi.advanceTimersByTimeAsync(12_000)
    const retry = root!.get('button.is-primary')
    expect(retry.text()).toBe('重试打开')
    await retry.trigger('click')
    await vi.advanceTimersByTimeAsync(0)
    expect(root!.text()).toBe('新页面')
    finish({ default: { template: '<div>已过时</div>' } })
    await vi.advanceTimersByTimeAsync(0)
    expect(root!.text()).toBe('新页面')
    expect(router.currentRoute.value.fullPath).toBe('/market-overview?tab=teams')
    expect(load).toHaveBeenCalledTimes(2)
  })
})
