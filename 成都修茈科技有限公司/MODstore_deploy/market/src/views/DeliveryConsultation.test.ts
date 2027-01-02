import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import CustomerDeliveriesView from './CustomerDeliveriesView.vue'

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
const account = reactive({ user: { id: 53 } })
vi.mock('../infrastructure/http/client', () => ({
  requestJson: (url: string, options: RequestInit) => options.method === 'POST'
    ? post(url, JSON.parse(String(options.body))) : get(url),
}))
vi.mock('../api/shared', () => ({ requestStreamResponse: vi.fn() }))
vi.mock('../api', async () => ({ api: (await import('../api/delivery')).delivery }))
vi.mock('../stores/auth', () => ({ useAuthStore: () => account }))
vi.mock('../components/SolutionIntakeFollowup.vue', () => ({ default: { template: '<div />' } }))
vi.mock('../infrastructure/storage/tokenStore', () => ({ signupSecret: null }))

// Synthetic API fixture only. No contact lookup, approval, payment or code issuance.
const plan = {
  market_user_id: 53, landing_contact_id: 71, work_order_no: 'WO-fiction', enterprise_subject_id: 'fiction',
  approval_digest: 'a'.repeat(64), status: 'issued', pricing_status: 'pending_quote',
  summary: '虚构甲厂入库核对', delivery_scope: '按收货单号核对入库数量', acceptance_criteria: '列出全部差异',
}
const select = '.offers [data-consultation]'
const check = 'form input[type=checkbox]'
const path = '/api/customer-service/custom-deliveries'
let plans: (typeof plan)[]
async function open(rows = [plan]) {
  plans = rows
  get.mockImplementation(async url => {
    if (url === '/api/enterprise-solutions/offers') return { ok: true, plans }
    if (url === path + '?limit=50') return { items: [] }
    throw Error(url)
  })
  post.mockResolvedValue({ id: 91 })
  const view = mount(CustomerDeliveriesView)
  await flushPromises()
  return view
}
afterEach(() => { vi.resetAllMocks(); account.user.id = 53 })

it('carries only the selected consultation after confirmation and requires reconfirmation after edits', async () => {
  const verified = { ...plan, pricing_status: 'verified_quote', pricing_summary: '虚构报价 Q1' }
  const view = await open([{ ...plan, landing_contact_id: 94, work_order_no: 'WO-other' }, verified])
  await view.findAll(select).at(-1)!.trigger('click')
  await view.get('form').trigger('submit')
  expect(post).not.toHaveBeenCalled()
  await view.get(check).setValue(true)
  await view.get('form input[type=text], form input:not([type])').setValue('虚构甲厂二期')
  expect(view.get(check).element).toHaveProperty('checked', false)
  await view.get(check).setValue(true)
  await view.get('form').trigger('submit')
  await flushPromises()
  expect(post).toHaveBeenCalledTimes(1)
  expect(post).toHaveBeenCalledWith(path, {
    kind: 'bundle', title: '虚构甲厂二期', requirements: plan.delivery_scope,
    acceptance_criteria: plan.acceptance_criteria, suggested_id: '', landing_contact_id: 71, approval_digest: plan.approval_digest,
  })
  expect(view.find(check).exists()).toBe(false)
  view.unmount()
})

it('keeps a standalone request unlinked even with a URL hint or another account’s plan', async () => {
  history.replaceState(null, '', '?solution=71')
  const view = await open([{ ...plan, market_user_id: 54 }])
  expect(view.text()).not.toContain('带入原咨询')
  await view.get('.toggle-button').trigger('click')
  await view.get('form input').setValue(plan.summary)
  for (const field of view.findAll('form textarea')) await field.setValue(plan.delivery_scope)
  await view.get('form').trigger('submit')
  await flushPromises()
  expect(post.mock.calls[0][0]).toBe(path)
  expect(post.mock.calls[0][1]).not.toHaveProperty('landing_contact_id')
  view.unmount()
  history.replaceState(null, '', '/')
})

it.each([{ approval_digest: 'b'.repeat(64) }, { status: 'revoked' }, { pricing_status: 'quote_changed' },
  { delivery_scope: '替换范围' }, { market_user_id: 54 }, { landing_contact_id: 72 }])(
  'blocks submission if the original offer changes %o', async change => {
    const view = await open()
    await view.get(select).trigger('click')
    await view.get(check).setValue(true)
    plans = [{ ...plan, ...change }]
    await view.get('form').trigger('submit')
    await flushPromises()
    expect(post).not.toHaveBeenCalled()
    expect(view.text()).toContain('重新选择并确认')
    view.unmount()
  },
)

it('discards the linked draft when the customer changes', async () => {
  const view = await open()
  await view.get(select).trigger('click')
  await view.get(check).setValue(true)
  account.user.id++
  await flushPromises()
  expect(view.find(check).exists()).toBe(false)
  expect(view.get('form textarea').element).toHaveProperty('value', '')
  expect(post).not.toHaveBeenCalled()
  view.unmount()
})

it('never posts after losing the server receipt during confirmation', async () => {
  const view = await open()
  await view.get(select).trigger('click')
  await view.get(check).setValue(true)
  plans = []
  await view.get('form').trigger('submit')
  await flushPromises()
  expect(post).not.toHaveBeenCalled()
  expect(view.find(check).exists()).toBe(false)
  view.unmount()
})

it('does not attach an unverified receipt on a failed refresh', async () => {
  const view = await open()
  await view.get(select).trigger('click')
  await view.get(check).setValue(true)
  get.mockRejectedValueOnce(new Error('离线读取失败'))
  await view.get('form').trigger('submit')
  await flushPromises()
  expect(post).not.toHaveBeenCalled()
  expect(view.get(check).element).toHaveProperty('checked', false)
  view.unmount()
})

it('requires customer acceptance of an authorized plan before customization', async () => {
  const view = await open([{ ...plan, status: 'authorized' }])
  expect(view.find(select).exists()).toBe(false)
  expect(view.text()).toContain('确认以上方案')
  view.unmount()
})
