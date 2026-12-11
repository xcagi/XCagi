import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { effectScope, ref } from 'vue'
import { usePersySourceDirectory } from './usePersySourceDirectory'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { invalidateEnterpriseSessionCache } from '@/utils/authSessionCache'
const { request } = vi.hoisted(() => ({ request: vi.fn() }))
vi.mock('@/api/knowledgeBase', () => ({ knowledgeBaseApi: { documentDirectory: request } }))
const scopes: ReturnType<typeof effectScope>[] = []
function setup() {
  const dataset = ref('first')
  const scope = effectScope(); scopes.push(scope)
  const state = scope.run(() => usePersySourceDirectory(dataset))!
  return { dataset, state }
}
const page = (id = 'original', total = 1, offset = 0) => ({ success: true, dataset_id: 'first', documents: id ? [{ document_id: id, source: id }] : [], total, offset, limit: 50, has_more: offset + 50 < total })
beforeEach(() => request.mockReset().mockResolvedValue(page()))
afterEach(() => { scopes.splice(0).forEach(scope => scope.stop()); vi.restoreAllMocks() })
it('uses bounded reads and resets paging before applying both filters', async () => {
  const { state } = setup()
  await state.pageSources(50)
  expect(request).toHaveBeenLastCalledWith('first', { offset: 50, limit: 50, query: '', tag: '' })
  await state.filterSources(' 合同 ', ' 财务 ')
  expect(request).toHaveBeenLastCalledWith('first', { offset: 0, limit: 50, query: '合同', tag: '财务' })
  expect(state.sourceDirectory.value.documents).toHaveLength(1)
})
it.each(['dataset', 'account', 'logout', 'unmount'])('clears rows and retires a late response after %s', async change => {
  const { dataset, state } = setup()
  await state.refreshSources()
  let resolve!: (value: unknown) => void
  request.mockReturnValueOnce(new Promise(yes => { resolve = yes }))
  const pending = state.refreshSources()
  expect(state.sourceDirectory.value.documents).toEqual([])
  if (change === 'dataset') dataset.value = 'second'
  if (change === 'account') productReadAccountEpoch.value++
  if (change === 'logout') invalidateEnterpriseSessionCache()
  if (change === 'unmount') scopes[0].stop()
  resolve(page('private-old'))
  await pending
  expect(state.sourceDirectory.value.documents).toEqual([])
  expect(state.loadingSources.value).toBe(false)
})
it('discards a slow old query and keeps the newer filter result', async () => {
  const { state } = setup()
  let finish!: (value: unknown) => void
  request.mockReturnValueOnce(new Promise(yes => { finish = yes })).mockResolvedValueOnce(page('new'))
  const old = state.filterSources('old', '')
  await state.filterSources('new', 'tag')
  finish(page('old'))
  await old
  expect(state.sourceDirectory.value.documents[0].document_id).toBe('new')
})
it.each([0, 51])('re-reads the current last page after deletion leaves total %s', async total => {
  const { state } = setup()
  request.mockResolvedValueOnce({ ...page('', total, 100) }).mockResolvedValueOnce(page(total ? 'survivor' : '', total, total ? 50 : 0))
  await state.pageSources(100)
  expect(request).toHaveBeenLastCalledWith('first', { offset: total ? 50 : 0, limit: 50, query: '', tag: '' })
  expect(state.sourceDirectory.value.total).toBe(total)
})
it('does not retain private rows on permission failure or an oversized response', async () => {
  const { state } = setup()
  await state.refreshSources()
  request.mockResolvedValueOnce({ success: false, message: '已撤权' })
  await state.refreshSources()
  expect(state.sourceDirectory.value.documents).toEqual([])
  expect(state.sourceError.value).toBe('已撤权')
  request.mockResolvedValueOnce({ ...page(), documents: Array.from({ length: 51 }, () => ({ source: 'bad' })) })
  await state.refreshSources()
  expect(state.sourceDirectory.value.documents).toEqual([])
  expect(state.sourceError.value).toContain('超出范围')
})

it('presents the original permission denial without exposing internal permission names', async () => {
  const { state } = setup()
  request.mockResolvedValueOnce({ success: false, error_code: 'dataset_permission_denied', message: 'dataset.read permission is required' })
  await state.refreshSources()
  expect(state.sourceError.value).toContain('当前账号无权')
  expect(state.sourceError.value).not.toContain('dataset.read')
})
