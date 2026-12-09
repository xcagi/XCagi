import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import XCmaxAdminOpsTab from '../../../admin-console/src/components/admin/XCmaxAdminOpsTab.vue'
import { xcmaxOpsApi } from '@/api/xcmaxOps'

vi.mock('@/api/xcmaxOps', () => ({
  xcmaxOpsApi: {
    closureStatus: vi.fn(), listJobs: vi.fn(), staffingOnboard: vi.fn(), staffingInstallLocal: vi.fn(),
  },
}))
vi.mock('@/utils/appDialog', () => ({ appAlert: vi.fn() }))

const rows = [
  { id: 'absent-from-catalog', in_catalog: false, local_installed: false },
  { id: 'registered-needs-install', in_catalog: true, local_installed: false },
  { id: 'installed', in_catalog: true, local_installed: true },
]
function snapshot(rosterRows = rows, verified = true) {
  return { success: true, data: { remote_verified: verified, deliverable: false, roster_rows: rosterRows } }
}
async function openDutyTab(attachTo?: HTMLElement) {
  const wrapper = mount(XCmaxAdminOpsTab, {
    attachTo,
    global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } },
  })
  await flushPromises()
  const [onboard, install] = wrapper.findAll('.staffing-actions button')
  return { wrapper, onboard, install }
}
beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(xcmaxOpsApi.closureStatus).mockResolvedValue(snapshot())
  vi.mocked(xcmaxOpsApi.listJobs).mockResolvedValue({ jobs: [{ id: 'job-1' }] })
  vi.mocked(xcmaxOpsApi.staffingOnboard).mockResolvedValue({ success: true })
  vi.mocked(xcmaxOpsApi.staffingInstallLocal).mockResolvedValue({ success: true })
})

it('reads one host snapshot on entry, onboards only missing catalog IDs and installs the registered local gap', async () => {
  const { onboard, install } = await openDutyTab()
  expect(xcmaxOpsApi.closureStatus).toHaveBeenCalledTimes(1)
  expect(install.text()).toContain('registered-needs-install')
  await onboard.trigger('click')
  await flushPromises()
  expect(xcmaxOpsApi.staffingOnboard).toHaveBeenCalledExactlyOnceWith({ employee_ids: ['absent-from-catalog'], dry_run: false })
  await install.trigger('click')
  await flushPromises()
  expect(xcmaxOpsApi.staffingInstallLocal).toHaveBeenCalledExactlyOnceWith({ employee_id: 'registered-needs-install' })
})

it.each([snapshot([], true), snapshot(rows, false), { success: false }, snapshot([rows[0], rows[0]])])(
  'keeps staffing actions disabled for an empty, unverified or malformed roster', async reply => {
    vi.mocked(xcmaxOpsApi.closureStatus).mockResolvedValue(reply)
    const { onboard, install } = await openDutyTab()
    expect(onboard.element.disabled).toBe(true)
    expect(install.element.disabled).toBe(true)
  },
)

it('preserves the jobs view when the host roster cannot be read', async () => {
  vi.mocked(xcmaxOpsApi.closureStatus).mockRejectedValue(new Error('编制连接中断'))
  const { wrapper, onboard, install } = await openDutyTab()
  expect(wrapper.text()).toContain('编制连接中断')
  expect(wrapper.text()).toContain('job-1')
  expect(onboard.element.disabled && install.element.disabled).toBe(true)
})

it('never uses an empty registration list or replaces an install target after a concurrent change', async () => {
  const { onboard, install } = await openDutyTab()
  vi.mocked(xcmaxOpsApi.closureStatus).mockResolvedValueOnce(snapshot([rows[1]]))
  await onboard.trigger('click')
  await flushPromises()
  expect(xcmaxOpsApi.staffingOnboard).not.toHaveBeenCalled()
  vi.mocked(xcmaxOpsApi.closureStatus).mockResolvedValueOnce(snapshot([{ ...rows[1], id: 'another-package' }]))
  await install.trigger('click')
  await flushPromises()
  expect(xcmaxOpsApi.staffingInstallLocal).not.toHaveBeenCalled()
  expect(install.text()).toContain('another-package')
})

it('switches from dispatch and jobs back to health with the original roster', async () => {
  const { wrapper } = await openDutyTab(document.body)
  const tabs = wrapper.findAll('.admin-section-nav button')
  const cards = wrapper.findAll('.admin-pane > .admin-card')
  expect(cards.map(card => card.isVisible())).toEqual([true, false, false])
  await tabs[1].trigger('click')
  expect(cards.map(card => card.isVisible())).toEqual([false, true, false])
  await tabs[2].trigger('click')
  expect(cards.map(card => card.isVisible())).toEqual([false, false, true])
  await tabs[0].trigger('click')
  expect(cards.map(card => card.isVisible())).toEqual([true, false, false])
  expect(cards[0].text()).toContain('计划编制')
  expect(xcmaxOpsApi.closureStatus).toHaveBeenCalledTimes(1)
  wrapper.unmount()
})


it('distinguishes a complete roster from pending delivery approvals using the host blocker evidence', async () => {
  const complete = Array.from({ length: 12 }, (_, index) => ({ id: 'role-' + index, in_catalog: true, local_installed: true }))
  vi.mocked(xcmaxOpsApi.closureStatus).mockResolvedValue({ success: true, data: {
    remote_verified: true, deliverable: false, roster_rows: complete,
    blockers: [{ code: 'PENDING_CHANGE_REQUESTS', count: 3 }],
  } })
  const { wrapper, onboard, install } = await openDutyTab()
  expect(wrapper.find('.health-statuses .badge-ok').text()).toBe('编制就绪')
  expect(wrapper.find('.health-statuses .badge-warn').text()).toBe('交付待处理')
  expect(wrapper.text()).toContain('待审变更申请 · 3 项')
  expect(onboard.element.disabled && install.element.disabled).toBe(true)
  wrapper.unmount()
})

it('does not show ready for an unverified or incomplete roster, even if deliverable is claimed', async () => {
  vi.mocked(xcmaxOpsApi.closureStatus).mockResolvedValue({ success: true, data: {
    remote_verified: true, deliverable: true, roster_rows: rows, blockers: [],
  } })
  const { wrapper } = await openDutyTab()
  expect(wrapper.find('.health-statuses .badge-ok').exists()).toBe(false)
  expect(wrapper.text()).toContain('编制待补齐')
  wrapper.unmount()
})


it('keeps proven staffing visible when change request status is unknown without enabling mutations', async () => {
  const complete = Array.from({ length: 12 }, (_, index) => ({ id: 'role-' + index, in_catalog: true, local_installed: true }))
  vi.mocked(xcmaxOpsApi.closureStatus).mockResolvedValue({ success: true, data: {
    catalog_verified: true, remote_verified: false, change_requests_verified: false,
    deliverable: false, roster_rows: complete, blockers: [{ code: 'CHANGE_REQUESTS_UNVERIFIED', count: 1 }],
  } })
  const { wrapper, onboard, install } = await openDutyTab()
  expect(wrapper.find('.health-statuses .badge-ok').text()).toBe('编制就绪')
  expect(wrapper.find('.health-statuses .badge-warn').text()).toBe('交付待核实')
  expect(wrapper.text()).toContain('变更审批状态未核实 · 1 项')
  expect(onboard.element.disabled && install.element.disabled).toBe(true)
  wrapper.unmount()
})

it.each([{ blockers: undefined }, { blockers: [{ code: 'PENDING_CHANGE_REQUESTS', count: '3' }] }, { blockers: [] }])('requires valid blocker evidence for delivery readiness', async ({ blockers }) => {
  const complete = [{ id: 'role-1', in_catalog: true, local_installed: true }]
  vi.mocked(xcmaxOpsApi.closureStatus).mockResolvedValue({ success: true, data: {
    catalog_verified: true, remote_verified: true, change_requests_verified: true,
    deliverable: true, roster_rows: complete, blockers,
  } })
  const { wrapper } = await openDutyTab()
  const badges = wrapper.findAll('.health-statuses .badge-ok').map(badge => badge.text())
  expect(badges).toEqual(Array.isArray(blockers) && blockers.length === 0 ? ['编制就绪', '交付就绪'] : ['编制就绪'])
  wrapper.unmount()
})
