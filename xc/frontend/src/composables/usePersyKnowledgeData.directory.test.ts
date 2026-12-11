import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { effectScope, ref } from 'vue'
import { usePersyKnowledgeData } from './usePersyKnowledgeData'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { invalidateEnterpriseSessionCache } from '@/utils/authSessionCache'
const api = vi.hoisted(() => ({ listDatasets: vi.fn(), status: vi.fn(), graph: vi.fn(), memories: vi.fn(), documentDirectory: vi.fn() }))
vi.mock('@/api/knowledgeBase', () => ({ PERSY_KNOWLEDGE_DATASET_ID: 'persy-knowledge', normalizeKnowledgeDatasetId: (s: string) => s, knowledgeBaseApi: api }))
vi.mock('@/utils/adminConsoleUrl', () => ({ isAdminConsoleSpa: () => false }))
const scopes: ReturnType<typeof effectScope>[] = []
function setup() { const scope = effectScope(); scopes.push(scope); return scope.run(() => usePersyKnowledgeData({ viewMode: ref('sources') }))! }
beforeEach(() => {
  Object.values(api).forEach(mock => mock.mockReset())
  api.listDatasets.mockResolvedValue({ success: true, datasets: { private: { document_count: 5000 } } })
  api.status.mockResolvedValue({ success: true, dataset_id: 'private', document_count: 5000, documents: [] })
  api.documentDirectory.mockResolvedValue({ success: true, dataset_id: 'private', documents: [{ document_id: 'original', source: 'private' }], total: 5000, offset: 0, limit: 50, has_more: true })
})
afterEach(() => scopes.splice(0).forEach(scope => scope.stop()))
it('loads counts and a bounded page without fetching a whole graph or memory list', async () => {
  const data = setup(); await data.refreshAll()
  expect(api.listDatasets).toHaveBeenCalledWith({ includeDocuments: false })
  expect(api.status).toHaveBeenCalledWith('private', { includeDocuments: false })
  expect(api.documentDirectory).toHaveBeenCalledWith('private', { offset: 0, limit: 50, query: '', tag: '' })
  expect(api.graph).not.toHaveBeenCalled(); expect(api.memories).not.toHaveBeenCalled()
  expect(data.documentCount.value).toBe(5000); expect(data.documents.value).toHaveLength(1)
})
it.each(['account', 'logout'])('clears old directory, counts and dataset names after %s', async change => {
  const data = setup(); await data.refreshAll()
  if (change === 'account') productReadAccountEpoch.value++
  else invalidateEnterpriseSessionCache()
  expect(data.documents.value).toEqual([]); expect(data.documentCount.value).toBe(0)
  expect(data.datasetOptions.value.map(row => row.id)).toEqual(['persy-knowledge'])
  expect(data.activeDatasetId.value).toBe('persy-knowledge')
})
it('does not restore old catalog names from a late request after account switch', async () => {
  const data = setup(); let finish!: (value: unknown) => void
  api.listDatasets.mockReturnValueOnce(new Promise(yes => { finish = yes }))
  const old = data.refreshAll(); productReadAccountEpoch.value++
  finish({ success: true, datasets: { private: { document_count: 5000 } } }); await old
  expect(data.datasetOptions.value.map(row => row.id)).toEqual(['persy-knowledge'])
  expect(api.documentDirectory).not.toHaveBeenCalled()
})
