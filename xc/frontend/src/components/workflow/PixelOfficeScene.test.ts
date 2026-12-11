import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import PixelOfficeScene from './PixelOfficeScene.vue'

const engine = vi.hoisted(() => ({ load: vi.fn(), stop: vi.fn(), start: vi.fn(), instances: 0, visibility: null as ((entries: any[]) => void) | null }))
vi.mock('@/utils/pixelOffice', () => ({
  TILE_SIZE: 16, loadOfficeAssets: engine.load, renderFrame: vi.fn(), applyOfficeActivity: vi.fn(),
  buildOfficeLayout: (zones: any[], desks: any[]) => ({ layout: { cols: 6, rows: 6 }, rooms: zones.map(zone => ({ ...zone, col: 0, row: 0, width: 6, count: desks.length })), unassigned: [], seats: desks.map((row, i) => ({ empId: row.empId, id: i + 1, seatId: row.empId, col: 1, row: 2 })) }),
  startGameLoop: (...args: unknown[]) => { engine.start(...args); return { stop: engine.stop } },
  OfficeState: class {
    layout: any; characters = new Map(); seats = new Map(); tileMap = []; furniture = []; selectedAgentId: number | null = null
    constructor(layout: any) { this.layout = layout; engine.instances++ }
    addAgent(id: number) { this.characters.set(id, {}) }
    update() {} getCharacters() { return [...this.characters.values()] }
  },
}))
vi.mock('@/composables/useWorkflowEmployeeDesks', () => ({ resolveDeskStatusLine: (row: any) => row.snapshot.stage }))
const rows = (state: string) => [{ empId: 'a', shortName: '员工甲', panelTitle: '员工甲', enabled: true, snapshot: { stage: state, officeState: state } }] as any
const zones = [{ id: 'one', label: '信息技术部', color: '#333', employeeIds: ['a'] }]
let hidden = false
beforeEach(() => {
  engine.load.mockReset().mockResolvedValue(undefined)
  engine.instances = 0; engine.stop.mockClear(); engine.start.mockClear(); hidden = false
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ imageSmoothingEnabled: false } as any)
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  vi.stubGlobal('IntersectionObserver', class { constructor(callback: any) { engine.visibility = callback } observe() {} disconnect() {} })
  vi.spyOn(window, 'matchMedia').mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() } as any)
})
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); delete (document as any).hidden })

describe('office animation lifecycle', () => {
  it('draws a late roster and clears a department filter that disappeared on resync', async () => {
    const wrapper = mount(PixelOfficeScene, { props: { desks: [], zones: [], selectedEmpId: null } })
    await flushPromises()
    expect(wrapper.get('[role="status"]').text()).toContain('部门编制尚未同步')
    await wrapper.setProps({ zones, desks: rows('working') })
    await flushPromises()
    expect(engine.start).toHaveBeenCalled()
    await wrapper.findAll('.pixel-office-zones button')[1].trigger('click')
    await wrapper.setProps({ zones: [{ ...zones[0], id: 'two', label: '平台部' }] })
    await flushPromises()
    expect(wrapper.get('.pixel-office-room').text()).toContain('平台部')
    expect(wrapper.get('[data-employee-id="a"]').text()).toContain('员工甲')
    wrapper.unmount()
  })
  it('keeps live desks clickable before the atlas loads and after a failure, then restores the canvas on retry', async () => {
    let fail!: (error: Error) => void
    engine.load.mockReturnValueOnce(new Promise((_, reject) => { fail = reject }))
    const wrapper = mount(PixelOfficeScene, { props: { desks: rows('working'), zones, selectedEmpId: null } })
    expect(wrapper.find('canvas').exists()).toBe(false)
    await wrapper.get('[data-employee-id="a"]').trigger('click')
    expect(wrapper.emitted('select')).toEqual([['a']])
    fail(new Error('办公室图像加载超时'))
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('加载超时')
    await wrapper.setProps({ desks: rows('offline') })
    expect(wrapper.get('[data-employee-id="a"]').attributes('data-office-state')).toBe('offline')
    await wrapper.get('[role="alert"] button').trigger('click')
    await flushPromises()
    expect(engine.load).toHaveBeenCalledTimes(2)
    expect(wrapper.find('canvas').exists()).toBe(true)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(engine.start).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('does not depend on modern media listeners or an available 2D context to display real seats', async () => {
    const removeListener = vi.fn()
    vi.mocked(window.matchMedia).mockReturnValue({ matches: false, addListener: vi.fn(), removeListener } as any)
    vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue(null)
    const wrapper = mount(PixelOfficeScene, { props: { desks: rows('working'), zones, selectedEmpId: null } })
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('无法创建办公室画布')
    expect(wrapper.get('[data-employee-id="a"]').text()).toContain('员工甲')
    expect(engine.start).not.toHaveBeenCalled()
    wrapper.unmount()
    expect(removeListener).toHaveBeenCalledOnce()
  })
  it('keeps the renderer instance on live status updates and stops when the snapshot becomes stale', async () => {
    const wrapper = mount(PixelOfficeScene, { props: { desks: rows('working'), zones, selectedEmpId: 'a' } })
    await flushPromises(); expect(engine.start).toHaveBeenCalled(); const instances = engine.instances
    engine.start.mockClear(); engine.stop.mockClear()
    await wrapper.setProps({ desks: rows('offline') }); await flushPromises()
    expect(engine.instances).toBe(instances); expect(engine.stop).toHaveBeenCalled(); expect(engine.start).not.toHaveBeenCalled()
    expect(wrapper.get('[data-employee-id="a"]').attributes('data-office-state')).toBe('offline')
    await wrapper.get('[data-employee-id="a"]').trigger('click'); expect(wrapper.emitted('select')).toEqual([['a']]); wrapper.unmount()
  })
  it('pauses off-screen and when the page is hidden, resuming only when visible', async () => {
    const wrapper = mount(PixelOfficeScene, { props: { desks: rows('working'), zones, selectedEmpId: null } })
    await flushPromises(); engine.start.mockClear(); engine.stop.mockClear()
    engine.visibility?.([{ isIntersecting: false }]); expect(engine.stop).toHaveBeenCalled(); expect(engine.start).not.toHaveBeenCalled()
    hidden = true; engine.visibility?.([{ isIntersecting: true }]); expect(engine.start).not.toHaveBeenCalled()
    hidden = false; document.dispatchEvent(new Event('visibilitychange')); expect(engine.start).toHaveBeenCalledOnce()
    const stopped = engine.stop.mock.calls.length; wrapper.unmount(); expect(engine.stop.mock.calls.length).toBeGreaterThan(stopped)
  })
})
