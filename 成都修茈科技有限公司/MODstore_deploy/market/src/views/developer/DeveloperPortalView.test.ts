import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it, vi } from 'vitest'
import DeveloperPortalView from './DeveloperPortalView.vue'

vi.mock('./DeveloperTokensPanel.vue', () => ({
  default: { template: '<div data-test="tokens-panel" />' },
}))
vi.mock('./DeveloperWebhooksPanel.vue', () => ({
  default: { template: '<div data-test="webhooks-panel" />' },
}))
vi.mock('./DeveloperDocsPanel.vue', () => ({
  default: { template: '<div data-test="docs-panel" />' },
}))

async function mountPortal(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/dev', component: DeveloperPortalView }],
  })
  await router.push(path)
  await router.isReady()
  const wrapper = mount(DeveloperPortalView, { global: { plugins: [router] } })
  return { router, wrapper }
}

describe('DeveloperPortalView', () => {
  it.each([
    ['/dev', 'tokens'],
    ['/dev?tab=tokens', 'tokens'],
    ['/dev?tab=docs', 'docs'],
    ['/dev?tab=webhooks', 'webhooks'],
    ['/dev?tab=unknown', 'tokens'],
    ['/dev?tab=docs&tab=webhooks', 'tokens'],
  ])('opens the expected panel from %s', async (path, panel) => {
    const { wrapper } = await mountPortal(path)
    try {
      expect(wrapper.find('[data-test="' + panel + '-panel"]').exists()).toBe(true)
      expect(wrapper.findAll('.dev-portal__tab[aria-pressed="true"]')).toHaveLength(1)
    } finally {
      wrapper.unmount()
    }
  })

  it('keeps the selected panel in the URL and preserves other query fields', async () => {
    const { router, wrapper } = await mountPortal('/dev?tab=tokens&source=site')
    try {
      await wrapper.findAll('.dev-portal__tab')[1].trigger('click')
      await flushPromises()
      expect(router.currentRoute.value.query).toEqual({ tab: 'webhooks', source: 'site' })
      expect(wrapper.find('[data-test="webhooks-panel"]').exists()).toBe(true)
      await router.push('/dev?tab=docs')
      await flushPromises()
      expect(wrapper.find('[data-test="docs-panel"]').exists()).toBe(true)
    } finally {
      wrapper.unmount()
    }
  })
})
