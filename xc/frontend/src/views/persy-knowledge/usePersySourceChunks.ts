import { ref, watch, type Ref } from 'vue'
import { getAuthSessionEpoch } from '@/utils/authSessionCache'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { knowledgeBaseApi, type KnowledgeBaseChunk, type KnowledgeBaseDocument } from '@/api/knowledgeBase'
import { errorText } from '@/composables/persyKnowledgeFormatters'

const PAGE_SIZE = 50

/** 资料来源分块预览：按文档顺序分页读取，供命中测试与解析结果核对。 */
export function usePersySourceChunks(options: { activeDatasetId: Ref<string> }) {
  const documentId = ref('')
  const documentLabel = ref('')
  const chunks = ref<KnowledgeBaseChunk[]>([])
  const total = ref(0)
  const loading = ref(false)
  const loadingMore = ref(false)
  const error = ref('')
  const mutationError = ref('')
  const canManage = ref(false)
  const saving = ref(false)
  let generation = 0
  let openedDataset = ''

  function reset(): void {
    generation++
    openedDataset = ''
    canManage.value = false
    saving.value = false
    mutationError.value = ''
    documentId.value = ''
    documentLabel.value = ''
    chunks.value = []
    total.value = 0
    loading.value = false
    loadingMore.value = false
    error.value = ''
  }

  watch([() => options.activeDatasetId.value, getAuthSessionEpoch, productReadAccountEpoch], reset, { flush: 'sync' })

  async function open(doc: KnowledgeBaseDocument, sourceDataset = options.activeDatasetId.value): Promise<void> {
    const id = String(doc.document_id || '')
    reset()
    if (!id) {
      error.value = '该资料缺少文档 ID，无法预览分块'
      return
    }
    openedDataset = sourceDataset
    documentId.value = id
    documentLabel.value = String(doc.source || id)
    loading.value = true
    const request = generation
    try {
      const result = await knowledgeBaseApi.documentChunks(openedDataset, id, {
        limit: PAGE_SIZE,
      })
      if (generation !== request) return
      canManage.value = openedDataset === options.activeDatasetId.value && result.can_manage_chunks === true
      if (!result.success) throw new Error(result.message || '加载分块失败')
      chunks.value = Array.isArray(result.chunks) ? result.chunks : []
      total.value = Number(result.total || chunks.value.length)
    } catch (cause) {
      if (generation !== request) return
      error.value = `加载分块失败：${errorText(cause)}`
    } finally {
      if (generation === request) loading.value = false
    }
  }

  async function loadMore(): Promise<void> {
    if (loading.value || loadingMore.value || !documentId.value) return
    if (chunks.value.length >= total.value) return
    loadingMore.value = true
    const request = generation
    try {
      const result = await knowledgeBaseApi.documentChunks(
        openedDataset,
        documentId.value,
        { offset: chunks.value.length, limit: PAGE_SIZE },
      )
      if (generation === request && result.success) {
        chunks.value = [...chunks.value, ...(Array.isArray(result.chunks) ? result.chunks : [])]
        total.value = Number(result.total || total.value)
      }
    } catch {
      // 保留已加载内容，用户可再次点击重试。
    } finally {
      if (generation === request) loadingMore.value = false
    }
  }

  async function toggle(chunk: KnowledgeBaseChunk): Promise<void> {
    if (openedDataset !== options.activeDatasetId.value || !canManage.value || saving.value || !chunk.chunk_key || !chunk.document_version || typeof chunk.enabled !== 'boolean') return
    const request = generation
    saving.value = true
    mutationError.value = ''
    try {
      const result = await knowledgeBaseApi.setChunkEnabled(
        openedDataset, documentId.value, chunk.chunk_key, chunk.document_version, !chunk.enabled,
      )
      if (request !== generation) return
      if (!result.success || typeof result.enabled !== 'boolean') {
        throw new Error(result.error_code || '请重新打开预览核对当前状态')
      }
      chunk.enabled = result.enabled
    } catch (cause) {
      if (request === generation) mutationError.value = `分块状态更新失败：${errorText(cause)}`
    } finally {
      if (request === generation) saving.value = false
    }
  }

  return {
    canManage, saving, mutationError, toggle,
    documentId,
    documentLabel,
    chunks,
    total,
    loading,
    loadingMore,
    error,
    open,
    reset,
    loadMore,
  }
}
