import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { agentRunsApi, type OwnerWorkbookPreview } from '@/api/agentRuns'
import { selectedWorkbookRows } from '@/composables/ownerWorkbookSelection'
import Panel from './ChatWorkbookAuthorization.vue'

vi.mock('@/api/agentRuns', () => ({ agentRunsApi: {
  previewOwnerWorkbooks: vi.fn(), confirmOwnerWorkbooks: vi.fn(), revokeOwnerWorkbooks: vi.fn(),
} }))
const books = [{ name: '库存', rows: [{ 品名: '桌子', 件数: 3 }] }]
const sheet = { sheet_name: '库存', sheet_index: 1 }
const selection = selectedWorkbookRows({ preview_data: { all_sheets: [{ ...sheet, sample_rows: books[0].rows }] } }, [sheet])
const preview = (): OwnerWorkbookPreview => ({
  scope_id: 'grant-1', preview: 'opaque-token', expires_at: Math.floor(Date.now() / 1000) + 300,
  max_cost_units: 2, steps: [{ tool_id: 'excel_analysis', action: 'export', params: { file_path: '库存.xlsx', rows: books[0].rows } }],
})
const wrappers: ReturnType<typeof mount>[] = []
function render() {
  const wrapper = mount(Panel, { props: { selection, conversationId: 'chat-1', scopeKey: 'owner-7/tenant-2/session-a' },
    global: { stubs: { RouterLink: { props: ['to'], template: '<a><slot /></a>' } } } })
  wrappers.push(wrapper)
  return wrapper
}
type Wrapper = ReturnType<typeof render>
const button = (ui: Wrapper, label: string) => ui.findAll('button').find(b => b.text().includes(label))!
const request = async (ui: Wrapper) => { await button(ui, '预览导出授权').trigger('click'); await flushPromises() }

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(agentRunsApi.previewOwnerWorkbooks).mockResolvedValue({ success: true, data: preview() })
  vi.mocked(agentRunsApi.revokeOwnerWorkbooks).mockResolvedValue({ success: true, data: { scope_id: 'grant-1', state: 'revoked' } })
})
afterEach(() => { wrappers.splice(0).forEach(ui => ui.unmount()); vi.useRealTimers() })

describe('chat workbook authorization', () => {
  it('sends actual selected cells, then confirms only the displayed server plan and links the original run', async () => {
    const ui = render()
    vi.mocked(agentRunsApi.confirmOwnerWorkbooks).mockResolvedValue({ success: true, data: { run_id: 'run-9', status: 'queued', user_id: '7', message: '' } })
    await request(ui)
    expect(agentRunsApi.previewOwnerWorkbooks).toHaveBeenCalledWith('chat-1', books)
    expect(agentRunsApi.confirmOwnerWorkbooks).not.toHaveBeenCalled()
    expect(ui.text()).toContain('桌子')
    expect(ui.text()).toContain('库存.xlsx')
    expect(ui.text()).toContain('费用上限 2')
    await button(ui, '以所有者身份').trigger('click'); await flushPromises()
    expect(agentRunsApi.confirmOwnerWorkbooks).toHaveBeenCalledWith('chat-1', 'opaque-token')
    expect(ui.emitted('created')).toEqual([['run-9']])
    expect(ui.text()).toContain('run-9')
    await button(ui, '撤销本次').trigger('click'); await flushPromises()
    expect(agentRunsApi.revokeOwnerWorkbooks).toHaveBeenCalledWith('grant-1')
    expect(ui.text()).toContain('服务端已撤销')
  })

  it.each(['session-b', 'tenant-b', 'account-b'])('retires a late preview on a scope change to %s', async scopeKey => {
    let resolve!: (value: { success: boolean; data: OwnerWorkbookPreview }) => void
    vi.mocked(agentRunsApi.previewOwnerWorkbooks).mockImplementationOnce(() => new Promise(r => { resolve = r }))
    const ui = render()
    await button(ui, '预览导出授权').trigger('click')
    await ui.setProps({ scopeKey })
    resolve({ success: true, data: preview() }); await flushPromises()
    expect(agentRunsApi.revokeOwnerWorkbooks).toHaveBeenCalledWith('grant-1')
    expect(button(ui, '以所有者身份')).toBeUndefined()
    expect(agentRunsApi.confirmOwnerWorkbooks).not.toHaveBeenCalled()
  })

  it('revokes an existing scope and ignores a late run receipt after conversation change', async () => {
    let resolve!: (value: Awaited<ReturnType<typeof agentRunsApi.confirmOwnerWorkbooks>>) => void
    vi.mocked(agentRunsApi.confirmOwnerWorkbooks).mockImplementationOnce(() => new Promise(r => { resolve = r }))
    const ui = render(); await request(ui); await button(ui, '以所有者身份').trigger('click')
    await ui.setProps({ conversationId: 'other' })
    resolve({ success: true, data: { run_id: 'other-personal-run', status: 'queued', user_id: '7', message: '' } }); await flushPromises()
    expect(ui.emitted('created')).toBeUndefined()
    expect(ui.text()).not.toContain('other-personal-run')
    expect(agentRunsApi.revokeOwnerWorkbooks).toHaveBeenCalledWith('grant-1')
  })

  it('retires a preview on page exit without keeping a reusable token in the page', async () => {
    const ui = render(); await request(ui)
    window.dispatchEvent(new Event('pagehide')); await flushPromises()
    expect(agentRunsApi.revokeOwnerWorkbooks).toHaveBeenCalledOnce()
    expect(agentRunsApi.revokeOwnerWorkbooks).toHaveBeenCalledWith('grant-1')
    expect(button(ui, '以所有者身份')).toBeUndefined()
    expect(agentRunsApi.confirmOwnerWorkbooks).not.toHaveBeenCalled()
  })

  it('blocks expired grants and never submits missing or mismatched row data', async () => {
    vi.useFakeTimers()
    const ui = render(); await request(ui)
    vi.advanceTimersByTime(301000); await ui.vm.$nextTick()
    expect(button(ui, '以所有者身份').attributes('disabled')).toBeDefined()
    expect(agentRunsApi.confirmOwnerWorkbooks).not.toHaveBeenCalled()
    await ui.setProps({ conversationId: 'new' })
    const unexpected = preview(); unexpected.steps[0].params.rows = [{ 品名: '不同的行' }]
    vi.mocked(agentRunsApi.previewOwnerWorkbooks).mockResolvedValueOnce({ success: true, data: unexpected })
    await request(ui)
    expect(button(ui, '以所有者身份')).toBeUndefined()
    expect(ui.text()).toContain('授权范围与所选工作表不符')
  })

  it('preserves the revoke control when the server cannot confirm cancellation', async () => {
    const ui = render(); await request(ui)
    vi.mocked(agentRunsApi.revokeOwnerWorkbooks).mockRejectedValueOnce(new Error('network'))
    await button(ui, '关闭').trigger('click'); await flushPromises()
    expect(ui.emitted('close')).toBeUndefined()
    expect(ui.text()).toContain('撤销未获确认')
    await button(ui, '关闭').trigger('click'); await flushPromises()
    expect(ui.emitted('close')).toHaveLength(1)
  })

  it('refuses unavailable rows, mixed cell types and partial multi-sheet selection', () => {
    expect(selectedWorkbookRows(null, []).workbooks).toEqual([])
    const ctx = { preview_data: { all_sheets: [{ ...sheet, sample_rows: books[0].rows }] } }
    expect(selectedWorkbookRows(ctx, [sheet, { sheet_name: '缺失', sheet_index: 2 }]).workbooks).toEqual([])
    expect(selectedWorkbookRows({ preview_data: { all_sheets: [{ ...sheet, sample_rows: [{ a: null }] }] } }, [sheet]).workbooks).toEqual([])
  })
})
