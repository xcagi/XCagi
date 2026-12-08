import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { h, nextTick } from 'vue'
import DataTable from './DataTable.vue'

let wrapper
afterEach(() => { wrapper?.unmount(); wrapper = undefined; vi.restoreAllMocks() })
function open(props = {}, slots = {}) {
  wrapper = mount(DataTable, { props: { columns: [{ key: 'name', label: '客户名称' }], ...props }, slots })
  return wrapper
}

describe('Business data table', () => {
  it('distinguishes an empty business dataset from loading and computes the complete column span', async () => {
    const view = open({ selectable: true, emptyText: '没有客户' }, { actions: () => h('button', '查看客户') })
    expect(view.get('.empty-state').text()).toBe('没有客户')
    expect(view.get('.empty-state').attributes('colspan')).toBe('3')
    await view.setProps({ loading: true })
    expect(view.get('.empty-state').text()).toBe('加载中...')
    await view.setProps({ data: [{ id: 1, name: 'SUNBIRD' }] })
    expect(view.text()).toContain('SUNBIRD')
    expect(view.get('.loading-state').text()).toBe('加载中...')
    await view.setProps({ loading: false, hasMore: false })
    expect(view.get('.no-more-tip').text()).toBe('没有更多数据了')
    expect(view.find('.loading-state').exists()).toBe(false)
  })

  it('can omit the loading row without claiming the data is empty', async () => {
    const view = open({ loading: true, showLoadingRow: false })
    expect(view.find('tbody .empty-state').exists()).toBe(false)
    await view.setProps({ loading: false })
    expect(view.find('tbody .empty-state').exists()).toBe(true)
  })

  it('renders nested fields with explicit missing defaults while retaining zero business values', () => {
    const view = open({ columns: [
      { key: 'customer.name', label: '客户' }, { key: 'amount', label: '金额' },
      { key: 'optional.value', label: '说明', default: '未填写' }, { key: 'missing', label: '缺项' },
    ], data: [{ id: 1, customer: { name: 'Mac验收客户' }, amount: 0 }, { id: 2, customer: null, amount: null }] })
    const rows = view.findAll('tbody tr')
    expect(rows[0].findAll('td').map((cell) => cell.text())).toEqual(['Mac验收客户', '0', '未填写', '-'])
    expect(rows[1].findAll('td').map((cell) => cell.text())).toEqual(['-', '-', '未填写', '-'])
  })

  it('passes actual row values and indexes to custom cells and action controls', async () => {
    const action = vi.fn()
    const view = open({ data: [{ id: 1, name: 'SUNBIRD' }] }, {
      'cell-name': ({ value }) => h('strong', `企业：${value}`),
      actions: ({ row, index }) => h('button', { onClick: () => action(row.id, index) }, '查看客户'),
    })
    expect(view.get('strong').text()).toBe('企业：SUNBIRD')
    await view.get('tbody button').trigger('click')
    expect(action).toHaveBeenCalledExactlyOnceWith(1, 0)
  })

  it('selects displayed customer IDs and publishes the selected set once for each checkbox change', async () => {
    vi.spyOn(console, 'log').mockImplementation(() => {})
    const view = open({ selectable: true, data: [{ id: 1, name: 'A' }, { id: 2, name: 'B' }] })
    await view.findAll('tbody input')[0].setValue(true)
    await nextTick()
    expect(view.emitted('update:selectedIds')).toEqual([[[1]]])
    expect(view.emitted('select-change')).toEqual([[[1]]])
    await view.get('thead input').setValue(true)
    await nextTick()
    expect(view.emitted('update:selectedIds').at(-1)).toEqual([[1, 2]])
    await view.get('thead input').setValue(false)
    await nextTick()
    expect(view.emitted('update:selectedIds').at(-1)).toEqual([[]])
  })

  it('syncs an external selection without echoing a second update back to its parent', async () => {
    const view = open({ selectable: true, data: [{ id: 1, name: 'A' }, { id: 2, name: 'B' }], selectedIds: [1] })
    expect(view.findAll('tbody input')[0].element.checked).toBe(true)
    await view.setProps({ selectedIds: [2] })
    await nextTick()
    expect(view.findAll('tbody input').map((input) => input.element.checked)).toEqual([false, true])
    expect(view.emitted('update:selectedIds')).toBeUndefined()
    await view.setProps({ data: [{ id: 2, name: 'B updated' }] })
    expect(view.text()).toContain('B updated')
  })

  it('supports custom row identifiers and its public select-all/clear-selection controls', async () => {
    const view = open({ selectable: true, rowKey: 'customerId', data: [{ customerId: 'C1', name: 'A' }, { customerId: 'C2', name: 'B' }] })
    view.vm.selectAll()
    await nextTick()
    await nextTick()
    expect(view.emitted('update:selectedIds').at(-1)).toEqual([['C1', 'C2']])
    expect(view.get('thead input').element.checked).toBe(true)
    view.vm.clearSelection()
    await nextTick()
    expect(view.emitted('update:selectedIds').at(-1)).toEqual([[]])
    expect(view.get('thead input').element.checked).toBe(false)
  })

  it.each([{ loading: true }, { hasMore: false }])('does not request more data while unavailable: %s', async (flags) => {
    const view = open({ data: [{ id: 1, name: 'A' }], ...flags })
    await view.get('.data-table-wrapper').trigger('scroll')
    expect(view.emitted('load-more')).toBeUndefined()
  })

  it.each([1000, 10000])('bounds mounted rows for %i records without truncating selection or actions', async (count) => {
    const data = Array.from({ length: count }, (_, id) => ({ id, name: `客户 ${id}` }))
    const action = vi.fn()
    const view = open({ data, selectable: true }, {
      actions: ({ row, index }) => h('button', { onClick: () => action(row.id, index) }, '查看'),
    })
    expect(view.findAll('tbody tr[data-row-id]')).toHaveLength(100)
    await view.get('.data-table-pages button:last-child').trigger('click')
    expect(view.findAll('tbody tr[data-row-id]')).toHaveLength(100)
    await view.get('tbody button').trigger('click')
    expect(action).toHaveBeenCalledWith(100, 100)
    view.vm.selectAll()
    await nextTick()
    expect(view.emitted('update:selectedIds').at(-1)[0]).toHaveLength(count)
    await view.setProps({ highlightId: count - 1 })
    await nextTick()
    expect(view.find(`[data-row-id="${count - 1}"]`).exists()).toBe(true)
    expect(view.findAll('tbody tr[data-row-id]')).toHaveLength(100)
    await view.setProps({ highlightId: '', data: data.slice(0, 2) })
    expect(view.findAll('tbody tr[data-row-id]')).toHaveLength(2)
  })

  it('supports accessible column widths, numeric local sorting and explicit remote sorting', async () => {
    const data = [{ id: 1, quantity: 20 }, { id: 2, quantity: 3 }]
    const view = open({ columns: [{ key: 'quantity', label: '库存', sortable: true, width: 120, minWidth: 80, align: 'right' }], data })
    expect(view.get('thead th:nth-child(1)').attributes('style')).toContain('width: 120px')
    const heading = view.get('.data-table-sort')
    await heading.trigger('click')
    expect(view.findAll('tbody tr[data-row-id]').map((row) => row.attributes('data-row-id'))).toEqual(['2', '1'])
    expect(view.get('thead th').attributes('aria-sort')).toBe('ascending')
    expect(view.emitted('sort-change')?.at(-1)).toEqual([{ key: 'quantity', order: 'ascending', scope: 'loaded' }])
    await heading.trigger('click')
    expect(view.findAll('tbody tr[data-row-id]').map((row) => row.attributes('data-row-id'))).toEqual(['1', '2'])
    await heading.trigger('click')
    expect(view.get('thead th').attributes('aria-sort')).toBe('none')
    await view.setProps({ remoteSort: true })
    await heading.trigger('click')
    expect(view.emitted('sort-change')?.at(-1)?.[0]).toMatchObject({ scope: 'server' })
    expect(view.findAll('tbody tr[data-row-id]').map((row) => row.attributes('data-row-id'))).toEqual(['1', '2'])
  })

  it('shows read failures rather than a misleading empty result and allows retry', async () => {
    const view = open({ error: '客户读取失败', data: [] })
    expect(view.get('tbody [role="alert"]').text()).toContain('客户读取失败')
    await view.get('.data-table-retry').trigger('click')
    expect(view.emitted('retry')).toEqual([[]])
    await view.setProps({ error: '' })
    expect(view.get('.empty-state').text()).toBe('暂无数据')
  })

  it('synchronizes select-all with a controlled external selection', async () => {
    const view = open({ selectable: true, rowKey: 'recordId', data: [{ id: 7, recordId: 'A' }, { id: 8, recordId: 'B' }], selectedIds: ['A', 'B'] })
    expect(view.get('thead input').element.checked).toBe(true)
    await view.setProps({ selectedIds: ['B'] })
    await nextTick()
    expect(view.get('thead input').element.checked).toBe(false)
    expect(view.findAll('tbody input').map((item) => item.element.checked)).toEqual([false, true])
  })

  it('updates select-all across loaded pages, external selection and replacement data', async () => {
    const data = Array.from({ length: 1000 }, (_, index) => ({ recordId: String(index), name: 'A' }))
    const ids = data.map(row => row.recordId)
    const view = open({ selectable: true, rowKey: 'recordId', data, selectedIds: ids })
    expect(view.get('thead input').element.checked).toBe(true)
    await view.get('.data-table-pages button:last-child').trigger('click')
    expect(view.get('thead input').element.checked).toBe(true)
    await view.setProps({ selectedIds: ids.slice(0, -1) })
    await nextTick()
    expect(view.get('thead input').element.checked).toBe(false)
    await view.setProps({ data: data.slice(0, -1) })
    expect(view.get('thead input').element.checked).toBe(true)
    await view.setProps({ data: [] })
    expect(view.get('thead input').element.checked).toBe(false)
    expect(view.emitted('update:selectedIds')).toBeUndefined()
  })

  it('keeps numeric and string identifiers distinct and tolerates extra selected IDs', async () => {
    const view = open({ selectable: true, data: [{ id: 1 }, { id: '2' }], selectedIds: ['1', '2'] })
    expect(view.get('thead input').element.checked).toBe(false)
    await view.setProps({ selectedIds: [1, '2', 'extra'] })
    await nextTick()
    expect(view.get('thead input').element.checked).toBe(true)
    expect(view.emitted('update:selectedIds')).toBeUndefined()
  })

  it('preserves identity selection for rows without scalar IDs', async () => {
    const row = { name: 'fallback' }
    const view = open({ selectable: true, data: [row], selectedIds: [row] })
    expect(view.get('thead input').element.checked).toBe(true)
    await view.setProps({ selectedIds: [{ name: 'fallback' }] })
    await nextTick()
    expect(view.get('thead input').element.checked).toBe(false)
  })

  it('requests the next page only near the bottom of the actual scroll container', async () => {
    const view = open({ data: [{ id: 1, name: 'A' }] })
    const scroll = view.get('.data-table-wrapper')
    Object.defineProperties(scroll.element, { scrollTop: { value: 0, writable: true }, scrollHeight: { value: 1000 }, clientHeight: { value: 500 } })
    await scroll.trigger('scroll')
    expect(view.emitted('load-more')).toBeUndefined()
    scroll.element.scrollTop = 401
    await scroll.trigger('scroll')
    expect(view.emitted('load-more')).toEqual([[]])
    expect(view.get('.has-more-tip').text()).toBe('滚动加载更多')
  })
  it('shows a later page failure with existing rows and waits for explicit retry', async () => {
    const view = open({ data: [{ id: 1, name: '已有客户' }], hasMore: true, error: '下一页读取失败' })
    expect(view.text()).toContain('已有客户')
    expect(view.get('tbody [role="alert"]').text()).toContain('下一页读取失败')
    expect(view.find('.has-more-tip').exists()).toBe(false)
    await view.get('.data-table-wrapper').trigger('scroll')
    expect(view.emitted('load-more')).toBeUndefined()
    await view.get('.data-table-retry').trigger('click')
    expect(view.emitted('retry')).toEqual([[]])
    await view.setProps({ loading: true, hasMore: false })
    expect(view.get('.data-table-wrapper').attributes('aria-busy')).toBe('true')
    expect(view.find('.no-more-tip').exists()).toBe(false)
    await view.setProps({ loading: false, error: '' })
    expect(view.get('.no-more-tip').text()).toBe('没有更多数据了')
  })

  it('uses one controlled server page without pretending that loaded rows are the entire dataset', async () => {
    const view = open({ data: [{ id: 51, name: '客户51' }], serverPagination: { page: 2, pageSize: 50, total: 130 }, hasMore: true })
    expect(view.get('nav').attributes('aria-label')).toBe('服务端分页')
    expect(view.get('nav').text()).toContain('2 / 3 · 共 130 条')
    expect(view.find('.has-more-tip').exists()).toBe(false)
    expect(view.find('.no-more-tip').exists()).toBe(false)
    await view.get('.data-table-wrapper').trigger('scroll')
    expect(view.emitted('load-more')).toBeUndefined()
    await view.get('nav button:last-child').trigger('click')
    expect(view.emitted('page-change')).toEqual([[3]])
    expect(view.get('nav').text()).toContain('2 / 3')
    await view.setProps({ serverPagination: { page: 3, pageSize: 50, total: 130 }, loading: true })
    expect(view.get('nav button:first-child').element.disabled).toBe(true)
    expect(view.get('nav button:last-child').element.disabled).toBe(true)
  })

})
