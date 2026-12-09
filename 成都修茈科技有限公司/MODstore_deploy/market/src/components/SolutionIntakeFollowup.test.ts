import { mount, flushPromises } from '@vue/test-utils'
import { reactive } from 'vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import SolutionIntakeFollowup from './SolutionIntakeFollowup.vue'

const { get, post, replace } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), replace: vi.fn() }))
const account = reactive({ user: { id: 8 } as { id: number } | null })
const route = reactive({ query: { solution: '9' } })
vi.mock('../api/http', () => ({ get, post }))
vi.mock('../stores/auth', () => ({ useAuthStore: () => account }))
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({ replace }) }))
beforeEach(() => { vi.resetAllMocks(); account.user = { id: 8 }; route.query.solution = '9' })
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

it('updates waiting receipts and sends the customer answer to the same work order', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  get.mockResolvedValueOnce({ status: 'waiting', fields: [], answers: {} })
    .mockResolvedValueOnce({ status: 'questions', fields: ['schedule'], answers: {} })
  post.mockResolvedValueOnce({ status: 'answered', fields: [], answers: { schedule: '九月试点' } })
  const view = mount(SolutionIntakeFollowup)
  await flushPromises()
  expect(view.text()).toContain('目前没有待答问题')
  await vi.advanceTimersByTimeAsync(30000)
  await flushPromises()
  expect(view.text()).toContain('何时开始试点')
  expect(view.text()).not.toContain('现有系统')
  await view.get('textarea').setValue('九月试点')
  await view.get('form').trigger('submit')
  await flushPromises()
  expect(post).toHaveBeenCalledWith('/api/enterprise-solutions/9/followup', { answers: { schedule: '九月试点' } })
  expect(view.text()).toContain('九月试点')
  view.unmount()
  vi.restoreAllMocks()
})

it('drops a late private response on account change and resolves audit codes through the current route', async () => {
  let finish: ((v: unknown) => void) | undefined
  get.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  get.mockResolvedValueOnce({ status: 'waiting', fields: [] })
  const view = mount(SolutionIntakeFollowup)
  account.user = { id: 17 }
  finish?.({ status: 'answered', answers: { schedule: '旧账号时间' }, fields: [] })
  await flushPromises()
  expect(view.text()).not.toContain('旧账号时间')
  route.query.solution = ''
  await flushPromises()
  await view.get('input').setValue('XC-000123')
  await view.get('form').trigger('submit')
  expect(replace).toHaveBeenCalledWith({ query: { solution: '123' } })
  view.unmount()
})
