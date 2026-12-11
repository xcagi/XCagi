import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { effectScope, ref } from 'vue'
import { usePersyKnowledgeData, type PersyKnowledgeViewMode } from './usePersyKnowledgeData'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { invalidateEnterpriseSessionCache } from '@/utils/authSessionCache'
const api = vi.hoisted(() => ({ listDatasets: vi.fn(), status: vi.fn(), graph: vi.fn(), memories: vi.fn(), documentDirectory: vi.fn() }))
vi.mock('@/api/knowledgeBase', () => ({ PERSY_KNOWLEDGE_DATASET_ID: 'persy-knowledge', normalizeKnowledgeDatasetId: (s: string) => s, knowledgeBaseApi: api }))
vi.mock('@/utils/adminConsoleUrl', () => ({ isAdminConsoleSpa: () => false }))
const scopes: ReturnType<typeof effectScope>[] = []
function setup(viewMode = ref<PersyKnowledgeViewMode>('sources')) {
  const scope = effectScope()
  scopes.push(scope)
  return scope.run(() => usePersyKnowledgeData({ viewMode }))!
}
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

function mockProjection(version: string) {
  api.listDatasets.mockResolvedValue({ success: true, datasets: { 'persy-knowledge': { document_count: 2 }, private: { document_count: 1 } } })
  api.graph.mockImplementation(async (datasetId: string) => ({ success: true, nodes: [{ id: version + ':' + datasetId, type: 'source' }], edges: [] }))
  api.memories.mockResolvedValue({ success: true, memories: [{ id: version, status: 'active' }] })
}

it.each(['graph', 'cards', 'memories'] as const)('invalidates projections during source refresh and reloads on return to %s', async mode => {
  mockProjection('old')
  const viewMode = ref<PersyKnowledgeViewMode>('graph')
  const data = setup(viewMode)
  await data.refreshAll()
  expect(data.graph.value?.nodes[0].id).toBe('old:persy-knowledge')
  expect(data.memories.value[0].id).toBe('old')

  viewMode.value = 'sources'
  expect(data.graph.value).toBeNull()
  expect(data.memories.value).toEqual([])
  expect(data.selectedNode.value).toBeNull()
  // The same refresh is used after deleting a source; no graph/memory fetch in this mode.
  mockProjection('fresh')
  await data.refreshAll()
  expect(api.graph).toHaveBeenCalledTimes(1)
  expect(api.memories).toHaveBeenCalledTimes(1)
  viewMode.value = mode
  await vi.waitFor(() => {
    expect(data.graph.value?.nodes[0].id).toBe('fresh:persy-knowledge')
    expect(data.memories.value[0].id).toBe('fresh')
  })
})

it('returns to the current dataset rather than the old graph after switching sources', async () => {
  mockProjection('current')
  const viewMode = ref<PersyKnowledgeViewMode>('graph')
  const data = setup(viewMode)
  await data.refreshAll()
  viewMode.value = 'sources'
  data.datasetIdInput.value = 'private'
  await data.applyDataset()
  expect(data.graph.value).toBeNull()
  viewMode.value = 'cards'
  await vi.waitFor(() => expect(data.graph.value?.nodes[0].id).toBe('current:private'))
  expect(data.memories.value).toEqual([])
})

it('discards in-flight graph and memory replies when entering sources', async () => {
  mockProjection('current')
  let finishGraph!: (value: unknown) => void
  let finishMemories!: (value: unknown) => void
  api.graph.mockReturnValueOnce(new Promise(resolve => { finishGraph = resolve }))
  api.memories.mockReturnValueOnce(new Promise(resolve => { finishMemories = resolve }))
  const viewMode = ref<PersyKnowledgeViewMode>('graph')
  const data = setup(viewMode)
  const old = data.refreshAll()
  await vi.waitFor(() => {
    expect(api.graph).toHaveBeenCalledTimes(1)
    expect(api.memories).toHaveBeenCalledTimes(1)
  })
  viewMode.value = 'sources'
  finishGraph({ success: true, nodes: [{ id: 'stale', type: 'source' }], edges: [] })
  finishMemories({ success: true, memories: [{ id: 'stale', status: 'active' }] })
  await old
  expect(data.graph.value).toBeNull()
  expect(data.memories.value).toEqual([])
  expect(data.loadingGraph.value).toBe(false)
  expect(data.loadingMemories.value).toBe(false)
})

it('does not display the previous projection when the current authorized refresh fails', async () => {
  mockProjection('old')
  const viewMode = ref<PersyKnowledgeViewMode>('graph')
  const data = setup(viewMode)
  await data.refreshAll()
  viewMode.value = 'sources'
  api.graph.mockRejectedValue(new Error('denied'))
  api.memories.mockRejectedValue(new Error('denied'))
  viewMode.value = 'memories'
  await vi.waitFor(() => expect(data.pageError.value).toContain('denied'))
  expect(data.graph.value).toBeNull()
  expect(data.memories.value).toEqual([])
  expect(data.selectedNode.value).toBeNull()
})

it('rejects an incomplete graph before publishing it to the page', async () => {
  const data = setup()
  api.graph.mockResolvedValueOnce({ success: true, data: [] })
  await expect(data.refreshGraph()).rejects.toThrow('知识图谱数据不完整')
  expect(data.graph.value).toBeNull()
  expect(data.graphNodeCount.value).toBe(0)
  expect(data.graphEdgeCount.value).toBe(0)
  expect(data.loadingGraph.value).toBe(false)
})
