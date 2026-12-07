import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { beforeEach, expect, it, vi } from 'vitest'
import EnterpriseSolutionOffers from './EnterpriseSolutionOffers.vue'

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
const account = reactive({ user: { id: 17 } as { id: number } | null })
vi.mock('../api/http', () => ({ get, post }))
vi.mock('../stores/auth', () => ({ useAuthStore: () => account }))
const offer = { landing_contact_id: 8, work_order_no: 'WO-fixture', summary: '销售核对方案', delivery_scope: '测试范围', acceptance_criteria: '同单核对', pricing_status: 'verified_quote', pricing_summary: 'Q-6 · CNY 123.45', approval_digest: 'v1', status: 'authorized' }
beforeEach(() => { vi.resetAllMocks(); account.user = { id: 17 } })

it('requires confirmation of the displayed version before revealing a private code', async () => {
  get.mockResolvedValue({ ok: true, plans: [offer] })
  post.mockResolvedValue({ ok: true, code: 'isolated-test-code', plan: { ...offer, status: 'issued' } })
  const view = mount(EnterpriseSolutionOffers)
  await flushPromises()
  expect(view.text()).toContain(offer.summary)
  expect(view.text()).toContain(offer.pricing_summary)
  expect(view.text()).toContain(offer.acceptance_criteria)
  expect(post).not.toHaveBeenCalled()
  await view.get('button').trigger('click')
  await flushPromises()
  expect(post).toHaveBeenCalledWith('/api/enterprise-solutions/8/accept', { accepted: true, approval_digest: 'v1', replace_code: false })
  expect(view.get('output').text()).toBe('isolated-test-code')
  account.user = null
  await flushPromises()
  expect(view.text()).not.toContain('isolated-test-code')
  view.unmount()
})

it('discards a late private response when the signed-in account changes', async () => {
  get.mockResolvedValueOnce({ ok: true, plans: [offer] }).mockResolvedValueOnce({ok: true, plans: []})
  let finish: (value: unknown) => void = () => {}
  post.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const view = mount(EnterpriseSolutionOffers)
  await flushPromises()
  await view.get('button').trigger('click')
  account.user = { id: 18 }
  finish({ ok: true, code: 'stale-code', plan: { ...offer, status: 'issued' } })
  await flushPromises()
  expect(view.text()).not.toContain('stale-code')
  expect(view.text()).not.toContain(offer.summary)
  view.unmount()
})
