import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { beforeEach, expect, it, vi } from 'vitest'
import EnterpriseSolutionHandoff from './EnterpriseSolutionHandoff.vue'
import { apiFetch } from '@/utils/apiBase'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'

vi.mock('@/utils/apiBase', () => ({ apiFetch: vi.fn() }))
vi.mock('@/utils/productReadAccountScope', () => ({ productReadAccountEpoch: ref(0) }))
vi.mock('@/utils/authSessionCache', () => ({
  captureAuthSession: () => {
    const epoch = productReadAccountEpoch.value
    return () => epoch === productReadAccountEpoch.value
  },
  getAuthSessionEpoch: () => 0,
}))

const row = { work_order_no: 'WO-demo', summary: '先核对每笔入库单', delivery_scope: '库管复核异常项', pricing_status: 'pending_quote', acceptance_criteria: '验收原始单据的三条异常' }
const ok = () => new Response(JSON.stringify({ plans: [row] }))

beforeEach(() => { vi.resetAllMocks() })

it('reads on request and lets the owner place an approved plan into an empty composer', async () => {
  vi.mocked(apiFetch).mockResolvedValue(ok())
  const panel = mount(EnterpriseSolutionHandoff, { props: { composerBusy: false } })
  expect(apiFetch).not.toHaveBeenCalled()
  Object.defineProperty(panel.get('details').element, 'open', { value: true })
  await panel.get('details').trigger('toggle')
  await flushPromises()
  expect(panel.text()).toContain(row.delivery_scope)
  expect(panel.text()).toContain('报价待确认')
  expect(panel.text()).toContain(row.summary)
  expect(panel.emitted('use')).toBeUndefined()
  const [prepare, execute] = panel.findAll('article button')
  await prepare.trigger('click')
  expect(panel.emitted('use')?.[0][0]).toContain('梳理')
  await execute.trigger('click')
  expect(panel.emitted('use')?.[0][0]).toContain(row.work_order_no)
  expect(panel.emitted('use')?.[0][0]).toContain(row.acceptance_criteria)
  expect(panel.emitted('use')?.[1][0]).toContain('已授权范围内执行')
  await panel.setProps({ composerBusy: true })
  expect(panel.get('button').attributes('disabled')).toBeDefined()
  productReadAccountEpoch.value++
  await flushPromises()
  expect(panel.text()).not.toContain(row.summary)
  panel.unmount()
})

it('discards a late response after an account switch', async () => {
  let finish!: (value: Response) => void
  vi.mocked(apiFetch).mockReturnValue(new Promise(resolve => { finish = resolve }))
  const panel = mount(EnterpriseSolutionHandoff, { props: { composerBusy: false } })
  Object.defineProperty(panel.get('details').element, 'open', { value: true })
  await panel.get('details').trigger('toggle')
  productReadAccountEpoch.value++
  finish(ok())
  await flushPromises()
  expect(panel.find('article').exists()).toBe(false)
  panel.unmount()
})

it('applies only on request and independently rechecks the current installation', async () => {
  const manifest = { steps: [{ action: '核对入库单', items: [{
    kind: 'system', status: 'ready', name: '库存', package_id: 'inventory', version: '1.0', sha256: 'a'.repeat(64),
  }] }] }
  const approved = { ...row, manifest, approval_digest: 'b'.repeat(64) }
  const checked = { work_order_no: row.work_order_no, approval_digest: approved.approval_digest,
    items: [{ step_index: 0, item_index: 0, status: 'verified', detail: '本机运行已核验' }] }
  vi.mocked(apiFetch)
    .mockResolvedValueOnce(new Response(JSON.stringify({ plans: [approved] })))
    .mockResolvedValueOnce(new Response(JSON.stringify({ ...checked, reported: false })))
    .mockResolvedValueOnce(new Response(JSON.stringify(checked)))
  const panel = mount(EnterpriseSolutionHandoff, { props: { composerBusy: false } })
  Object.defineProperty(panel.get('details').element, 'open', { value: true })
  await panel.get('details').trigger('toggle')
  await flushPromises()
  expect(panel.text()).toContain('inventory')
  expect(apiFetch).toHaveBeenCalledTimes(1)
  const [apply, verify] = panel.findAll('article button')
  await apply.trigger('click')
  await flushPromises()
  expect(apiFetch).toHaveBeenLastCalledWith('/api/workspace/enterprise-solutions/WO-demo/apply', { method: 'POST', cache: 'no-store' })
  expect(panel.text()).toContain('原工单回执尚未确认')
  await verify.trigger('click')
  await flushPromises()
  expect(apiFetch).toHaveBeenLastCalledWith('/api/workspace/enterprise-solutions/WO-demo/verification', { method: 'GET', cache: 'no-store' })
  expect(panel.text()).toContain('已根据本机当前安装文件和运行状态复核')
  panel.unmount()
})
