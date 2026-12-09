import { computed, ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { KnowledgeGraphNode, PersyMemoryRecord } from '@/api/knowledgeBase'
import { usePersyKnowledgeData } from './usePersyKnowledgeData'
import { usePersyMemoryGovernance } from './usePersyMemoryGovernance'
import { usePersyRecallQuery } from './usePersyRecallQuery'

const mocks = vi.hoisted(() => ({
  confirmMemory: vi.fn(),
  rejectMemory: vi.fn(),
  updateMemory: vi.fn(),
  deleteMemory: vi.fn(),
  omniscient: vi.fn(),
  listDatasets: vi.fn(),
  status: vi.fn(),
  graph: vi.fn(),
  memories: vi.fn(),
  rebuildIndex: vi.fn(),
  query: vi.fn(),
  queryStream: vi.fn(),
  multiQuery: vi.fn(),
  submitFeedback: vi.fn(),
  queryMemories: vi.fn(),
}))

vi.mock('@/api/knowledgeBase', () => ({
  PERSY_KNOWLEDGE_DATASET_ID: 'persy-knowledge',
  normalizeKnowledgeDatasetId: (value?: string) => value?.trim() || 'persy-knowledge',
  knowledgeBaseApi: mocks,
}))

vi.mock('@/utils/adminConsoleUrl', () => ({
  isAdminConsoleSpa: () => true,
}))

function memory(memoryId: string, status: 'pending' | 'active', strength: number) {
  return {
    memory_id: memoryId,
    memory_type: 'entity',
    statement: `${memoryId} statement`,
    status,
    scope: 'user',
    strength,
    value: {
      subject: '客户',
      predicate: '偏好',
      object: '周五交付',
      entities: [{ name: '客户', type: 'party', role: 'subject' }],
    },
  } satisfies PersyMemoryRecord
}

describe('Persy knowledge composables', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    for (const action of [mocks.confirmMemory, mocks.rejectMemory, mocks.updateMemory, mocks.deleteMemory, mocks.rebuildIndex]) {
      action.mockResolvedValue({ success: true })
    }
  })

  it('governs pending memories through confirm, reject, edit, and delete', async () => {
    const pending = memory('m-pending', 'pending', 0.4)
    const active = memory('m-active', 'active', 0.9)
    const memories = ref<PersyMemoryRecord[]>([active, pending])
    const selectedNode = ref<KnowledgeGraphNode | null>({
      id: 'memory:m-pending',
      label: 'pending',
      type: 'memory',
      metadata: { memory_id: pending.memory_id },
    })
    const selectMemory = vi.fn()
    const setIngestMessage = vi.fn()
    const governance = usePersyMemoryGovernance({
      activeDatasetId: ref('persy-knowledge'),
      memories,
      selectedNode,
      refreshMemories: vi.fn().mockResolvedValue(undefined),
      refreshGraph: vi.fn().mockResolvedValue(undefined),
      selectMemory,
      setIngestMessage,
    })

    expect(governance.selectedMemory.value?.memory_id).toBe(pending.memory_id)
    expect(governance.orderedMemories.value[0]?.memory_id).toBe(pending.memory_id)
    expect(governance.pendingMemoryCount.value).toBe(1)
    expect(governance.activeMemoryCount.value).toBe(1)

    governance.startMemoryEdit(pending)
    expect(governance.memoryEditing.value).toBe(true)
    governance.cancelMemoryEdit()
    expect(governance.memoryEditing.value).toBe(false)

    await governance.confirmMemory(pending)
    await governance.rejectMemory(pending)
    governance.startMemoryEdit(pending)
    governance.memoryDraftObject.value = '下周一交付'
    await governance.saveMemoryEdit()

    vi.spyOn(window, 'confirm').mockReturnValueOnce(true)
    await governance.deleteMemory(pending)

    expect(mocks.confirmMemory).toHaveBeenCalledWith('persy-knowledge', 'm-pending')
    expect(mocks.rejectMemory).toHaveBeenCalledWith('persy-knowledge', 'm-pending', 'user_rejected_from_persy')
    expect(mocks.updateMemory).toHaveBeenCalledWith(
      'persy-knowledge',
      'm-pending',
      expect.objectContaining({ reason: 'user_corrected_from_persy' }),
    )
    expect(mocks.deleteMemory).toHaveBeenCalledWith('persy-knowledge', 'm-pending', 'user_deleted_from_persy')
    expect(selectMemory).toHaveBeenCalled()
    expect(setIngestMessage).toHaveBeenLastCalledWith('记忆已删除')
  })

  it('resets an existing recall without querying the server', () => {
    const recall = usePersyRecallQuery({
      activeDatasetId: ref('persy-knowledge'),
      adminOmniscient: computed(() => false),
      omniscientQueryEnabled: ref(false),
      refreshMemories: vi.fn().mockResolvedValue(undefined),
      refreshGraph: vi.fn().mockResolvedValue(undefined),
      onRecallCommitted: vi.fn(),
    })
    recall.lastQuery.value = '客户偏好'
    recall.answerText.value = '周五交付'
    recall.resultChunks.value = [{ source: 'memory', text: '周五交付' }]
    expect(recall.recallState.value?.query).toBe('客户偏好')

    recall.resetRecall()

    expect(recall.recallState.value).toBeNull()
    expect(recall.answerText.value).toBe('')
    expect(recall.resultChunks.value).toEqual([])
  })

  it('places repeated verified references at code-point boundaries from the terminal answer', async () => {
    const verified = { index: 2, document_id: 'doc', dataset_id: 'other' }
    const answer = '甲😀。'
    mocks.queryStream.mockImplementation(async (_payload, handlers) => {
      handlers.onMeta({ success: true, chunks: [] })
      handlers.onDelta('unverified[9]')
      handlers.onDone({ answer, citations: [verified], answer_citation_occurrences: [
        { index: 2, offset: 2 }, { index: 9, offset: 2 }, { index: 2, offset: 2 },
      ] })
    })
    const recall = usePersyRecallQuery({
      activeDatasetId: ref('kb'), adminOmniscient: computed(() => false),
      omniscientQueryEnabled: ref(false), refreshMemories: vi.fn(), refreshGraph: vi.fn(),
      onRecallCommitted: vi.fn(),
    })
    recall.queryText.value = '来源'
    await recall.queryKnowledge()
    expect(recall.answerSegments.value).toEqual([
      { text: '甲😀', citation: verified }, { text: '', citation: verified }, { text: '。' },
    ])
    recall.streaming.value = false
    mocks.query.mockResolvedValueOnce({ success: true, chunks: [], answer, citations: [verified] })
    await recall.queryKnowledge()
    expect(recall.answerSegments.value).toEqual([])
    expect(recall.answerText.value).toBe(answer)
  })

  it('passes retrieval options to the knowledge query', async () => {
    mocks.queryStream.mockImplementation(
      async (_payload, handlers: { onMeta?: (d: unknown) => void; onDelta?: (t: string) => void; onDone?: (d: unknown) => void }) => {
        handlers.onMeta?.({ success: true, chunks: [], grounding: 0.8, answer_grounded: true })
        handlers.onDelta?.('退款')
        handlers.onDone?.({ answer: '退款流程', citations: [] })
      },
    )
    mocks.queryMemories.mockResolvedValue({ success: true, memories: [] })
    const recall = usePersyRecallQuery({
      activeDatasetId: ref('office-docking'),
      adminOmniscient: computed(() => false),
      omniscientQueryEnabled: ref(false),
      refreshMemories: vi.fn().mockResolvedValue(undefined),
      refreshGraph: vi.fn().mockResolvedValue(undefined),
      onRecallCommitted: vi.fn(),
    })
    recall.queryText.value = '退款流程'
    recall.retrievalMode.value = 'keyword'
    recall.expandSection.value = true
    recall.mmrLambda.value = 0.5

    await recall.queryKnowledge()

    expect(mocks.queryStream).toHaveBeenCalledWith(
      expect.objectContaining({
        datasetId: 'office-docking',
        query: '退款流程',
        retrievalMode: 'keyword',
        expandSection: true,
        mmrLambda: 0.5,
      }),
      expect.any(Object),
    )
    expect(recall.answerText.value).toBe('退款流程')
    expect(recall.grounding.value).toBe(0.8)
    expect(mocks.query).not.toHaveBeenCalled()
  })

  it('falls back to the non-stream query when streaming fails', async () => {
    mocks.queryStream.mockRejectedValue(new Error('stream failed: 502'))
    mocks.query.mockResolvedValue({
      success: true,
      dataset_id: 'office-docking',
      chunks: [],
      answer: '回退答案',
      answer_grounded: true,
    })
    mocks.queryMemories.mockResolvedValue({ success: true, memories: [] })
    const recall = usePersyRecallQuery({
      activeDatasetId: ref('office-docking'),
      adminOmniscient: computed(() => false),
      omniscientQueryEnabled: ref(false),
      refreshMemories: vi.fn().mockResolvedValue(undefined),
      refreshGraph: vi.fn().mockResolvedValue(undefined),
      onRecallCommitted: vi.fn(),
    })
    recall.queryText.value = '退款流程'

    await recall.queryKnowledge()

    expect(mocks.query).toHaveBeenCalled()
    expect(recall.answerText.value).toBe('回退答案')
  })

  function receiptRecall(dataset = 'office-docking') {
    const onRecallCommitted = vi.fn()
    const recall = usePersyRecallQuery({
      activeDatasetId: ref(dataset),
      adminOmniscient: computed(() => false),
      omniscientQueryEnabled: ref(false),
      refreshMemories: vi.fn().mockResolvedValue(undefined),
      refreshGraph: vi.fn().mockResolvedValue(undefined),
      onRecallCommitted,
    })
    recall.queryText.value = '退款流程'
    return { recall, onRecallCommitted }
  }

  it.each([
    { name: 'permission refusal', meta: { success: false }, done: { answer: '权限不足', no_answer: true } },
    { name: 'invalid filter', meta: { success: false }, done: { answer: '非法条件', no_answer: true } },
    { name: 'missing meta', meta: undefined, done: { answer: '误成功', no_answer: true } },
    { name: 'failed terminal', meta: { success: true, chunks: [{ source: 'partial' }] }, done: { success: false, message: '终态失败' } },
  ])('does not commit a failed stream: $name', async ({ meta, done }) => {
    mocks.queryStream.mockImplementationOnce(async (_payload, handlers) => {
      if (meta !== undefined) handlers.onMeta?.(meta)
      handlers.onDelta?.('失败流文本')
      handlers.onDone?.(done)
    })
    const { recall, onRecallCommitted } = receiptRecall()
    await recall.queryKnowledge()
    expect(recall.queryError.value).toContain('知识检索失败')
    expect(recall.queryMessage.value).toBe('')
    expect(recall.answerText.value).toBe('')
    expect(recall.resultChunks.value).toEqual([])
    expect(recall.recallState.value).toBeNull()
    expect(onRecallCommitted).not.toHaveBeenCalled()
    expect(mocks.query).not.toHaveBeenCalled()
  })

  it('commits a successful empty refusal as a legitimate no-answer', async () => {
    mocks.queryStream.mockImplementationOnce(async (_payload, handlers) => {
      handlers.onMeta?.({ success: true, chunks: [] })
      handlers.onDone?.({ answer: '无匹配', no_answer: true })
    })
    const { recall, onRecallCommitted } = receiptRecall()
    await recall.queryKnowledge()
    expect(recall.queryError.value).toBe('')
    expect(recall.queryMessage.value).toBe('未检索到相关知识')
    expect(recall.noAnswer.value).toBe(true)
    expect(onRecallCommitted).toHaveBeenCalledTimes(1)
  })

  it('preserves an explicit knowledge failure followed by a stream error without retrying', async () => {
    mocks.queryStream.mockImplementationOnce(async (_payload, handlers) => {
      handlers.onMeta?.({ success: false, chunks: [] })
      throw new Error('检索服务暂不可用')
    })
    const { recall, onRecallCommitted } = receiptRecall()
    await recall.queryKnowledge()
    expect(mocks.query).not.toHaveBeenCalled()
    expect(recall.queryError.value).toContain('检索服务暂不可用')
    expect(recall.answerText.value).toBe('')
    expect(recall.resultChunks.value).toEqual([])
    expect(recall.queryMessage.value).toBe('')
    expect(onRecallCommitted).not.toHaveBeenCalled()
  })

  it('clears provisional evidence when streaming and fallback both fail', async () => {
    mocks.queryStream.mockImplementationOnce(async (_payload, handlers) => {
      handlers.onMeta?.({ success: true, chunks: [{ source: 'partial' }] })
      handlers.onDelta?.('partial')
      throw new Error('stream interrupted')
    })
    mocks.query.mockRejectedValueOnce(new Error('fallback interrupted'))
    const { recall, onRecallCommitted } = receiptRecall()
    await recall.queryKnowledge()
    expect(recall.queryError.value).toContain('fallback interrupted')
    expect(recall.answerText.value).toBe('')
    expect(recall.resultChunks.value).toEqual([])
    expect(onRecallCommitted).not.toHaveBeenCalled()
    expect(mocks.query).toHaveBeenCalledTimes(1)
  })

  it('labels partial success when only memory recall returns evidence', async () => {
    mocks.queryStream.mockImplementationOnce(async (_payload, handlers) => {
      handlers.onMeta?.({ success: false, grounding: 0, answer_grounded: false })
      handlers.onDone?.({ answer: '权限不足', no_answer: true })
    })
    const memoryChunk = { source: 'memory', text: '周五交付', metadata: { memory_id: 'm1' } }
    mocks.queryMemories.mockResolvedValueOnce({ success: true, chunks: [memoryChunk] })
    const { recall, onRecallCommitted } = receiptRecall('persy-knowledge')
    await recall.queryKnowledge()
    expect(recall.resultChunks.value).toEqual([memoryChunk])
    expect(recall.queryMessage.value).toContain('仅为长期记忆')
    expect(recall.answerText.value).not.toContain('权限不足')
    expect(recall.grounding.value).toBeNull()
    expect(recall.answerGrounded.value).toBeNull()
    expect(recall.noAnswer.value).toBe(false)
    expect(onRecallCommitted).toHaveBeenCalledTimes(1)
  })

  it('queries every dataset when cross-dataset recall is enabled', async () => {
    mocks.multiQuery.mockResolvedValue({
      success: true,
      dataset_id: 'office-docking',
      chunks: [{ source: '送货单', text: '次日达', score: 0.9 }],
      answer: '次日达',
      answer_grounded: true,
    })
    mocks.queryMemories.mockResolvedValue({ success: true, memories: [] })
    const recall = usePersyRecallQuery({
      activeDatasetId: ref('office-docking'),
      adminOmniscient: computed(() => false),
      omniscientQueryEnabled: ref(false),
      crossDatasetIds: ref(['office-docking', 'persy-knowledge']),
      refreshMemories: vi.fn().mockResolvedValue(undefined),
      refreshGraph: vi.fn().mockResolvedValue(undefined),
      onRecallCommitted: vi.fn(),
    })
    recall.queryText.value = '送货时效'
    recall.crossDataset.value = true

    await recall.queryKnowledge()

    expect(mocks.multiQuery).toHaveBeenCalledWith(
      expect.objectContaining({
        datasetIds: ['office-docking', 'persy-knowledge'],
        query: '送货时效',
      }),
    )
    expect(mocks.queryStream).not.toHaveBeenCalled()
    expect(recall.answerText.value).toBe('次日达')
  })

  it('records answer feedback once per recall', async () => {
    mocks.queryStream.mockImplementation(
      async (_payload, handlers: { onMeta?: (d: unknown) => void; onDone?: (d: unknown) => void }) => {
        handlers.onMeta?.({
          success: true,
          chunks: [{ source: '退款.md', chunk_index: 0, score: 0.9 }],
        })
        handlers.onDone?.({ answer: '七天内可退款', citations: [] })
      },
    )
    mocks.queryMemories.mockResolvedValue({ success: true, memories: [] })
    mocks.submitFeedback.mockResolvedValue({ success: true })
    const recall = usePersyRecallQuery({
      activeDatasetId: ref('office-docking'),
      adminOmniscient: computed(() => false),
      omniscientQueryEnabled: ref(false),
      refreshMemories: vi.fn().mockResolvedValue(undefined),
      refreshGraph: vi.fn().mockResolvedValue(undefined),
      onRecallCommitted: vi.fn(),
    })
    recall.queryText.value = '退款流程'

    await recall.queryKnowledge()
    await recall.submitAnswerFeedback('up')
    await recall.submitAnswerFeedback('down')

    expect(mocks.submitFeedback).toHaveBeenCalledTimes(1)
    expect(mocks.submitFeedback).toHaveBeenCalledWith(
      expect.objectContaining({
        datasetId: 'office-docking',
        rating: 'up',
        query: '退款流程',
        answer: '七天内可退款',
        citations: [expect.objectContaining({ source: '退款.md', chunk_index: 0 })],
      }),
    )
    expect(recall.feedbackRating.value).toBe('up')
    expect(recall.feedbackMessage.value).toBe('感谢反馈')
  })

  it('applies a dataset and rebuilds its active index', async () => {
    mocks.listDatasets.mockResolvedValue({
      success: true,
      datasets: {
        'persy-knowledge': { document_count: 0, chunk_count: 0 },
        'office-docking': { document_count: 2, chunk_count: 2 },
      },
    })
    mocks.omniscient.mockResolvedValue({
      success: true,
      document_count: 1,
      datasets: {
        'tenant-space': { document_count: 1 },
        'persy-knowledge': { document_count: 1 },
      },
    })
    mocks.status.mockResolvedValue({
      success: true,
      dataset_id: 'tenant-space',
      document_count: 1,
      chunk_count: 1,
      documents: [],
    })
    mocks.graph.mockResolvedValue({
      success: true,
      dataset_id: 'tenant-space',
      nodes: [
        { id: 'root', label: 'root', type: 'core' },
        { id: 'source', label: 'source', type: 'source' },
      ],
      edges: [],
    })
    mocks.memories.mockResolvedValue({ success: true, memories: [] })

    const data = usePersyKnowledgeData({ viewMode: ref('graph') })
    data.datasetIdInput.value = ' tenant-space '
    await data.applyDataset()

    expect(data.activeDatasetId.value).toBe('tenant-space')
    expect(mocks.status).toHaveBeenCalledWith('tenant-space', { includeDocuments: false })
    expect(mocks.graph).toHaveBeenCalledWith('tenant-space')

    await data.rebuildActiveIndex()

    expect(mocks.rebuildIndex).toHaveBeenCalledWith('tenant-space')
    expect(data.rebuildingIndex.value).toBe(false)
  })

  it('opens the dataset that already holds uploaded documents', async () => {
    mocks.listDatasets.mockResolvedValue({
      success: true,
      datasets: {
        'persy-knowledge': { document_count: 0, chunk_count: 0 },
        'office-docking': { document_count: 2, chunk_count: 2 },
      },
    })
    mocks.omniscient.mockResolvedValue({ success: true, datasets: {} })
    mocks.status.mockResolvedValue({
      success: true,
      dataset_id: 'office-docking',
      document_count: 2,
      chunk_count: 2,
      documents: [],
      index: { semantic_embedding_available: true, embedding_count: 2 },
    })
    mocks.graph.mockResolvedValue({
      success: true,
      dataset_id: 'office-docking',
      nodes: [
        { id: 'root', label: 'root', type: 'core' },
        { id: 'source', label: '送货单', type: 'source' },
      ],
      edges: [],
    })
    mocks.memories.mockResolvedValue({ success: true, memories: [] })

    const data = usePersyKnowledgeData({ viewMode: ref('graph') })
    await data.refreshAll()

    expect(data.activeDatasetId.value).toBe('office-docking')
    expect(mocks.graph).toHaveBeenCalledWith('office-docking')
    expect(data.retrievalModeText.value).toBe('语义召回')
  })
})
