import { onScopeDispose, ref, watch, type Ref } from 'vue'
import { knowledgeBaseApi, type KnowledgeDocumentDirectory } from '@/api/knowledgeBase'
import { captureAuthSession, getAuthSessionEpoch } from '@/utils/authSessionCache'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { errorText } from '@/composables/persyKnowledgeFormatters'

export function usePersySourceDirectory(datasetId: Ref<string>) {
  const emptyPage = (): KnowledgeDocumentDirectory => ({ success: true, dataset_id: datasetId.value, documents: [], total: 0, offset: 0, limit: 50, has_more: false })
  const sourceDirectory = ref<KnowledgeDocumentDirectory>(emptyPage())
  const sourceQuery = ref('')
  const sourceTag = ref('')
  const loadingSources = ref(false)
  const sourceError = ref('')
  let requestEpoch = 0
  let offset = 0
  let limit = 50

  function resetSources(): void {
    requestEpoch++
    offset = 0
    sourceQuery.value = ''
    sourceTag.value = ''
    sourceDirectory.value = emptyPage()
    sourceError.value = ''
    loadingSources.value = false
  }
  watch([datasetId, productReadAccountEpoch, getAuthSessionEpoch], resetSources, { flush: 'sync' })
  onScopeDispose(resetSources)

  async function refreshSources(): Promise<void> {
    const epoch = ++requestEpoch
    const expectedDataset = datasetId.value
    const isCurrentSession = captureAuthSession()
    const current = () => epoch === requestEpoch && expectedDataset === datasetId.value && isCurrentSession()
    loadingSources.value = true
    sourceError.value = ''
    sourceDirectory.value = { ...emptyPage(), offset, limit }
    try {
      let page = await knowledgeBaseApi.documentDirectory(expectedDataset, { offset, limit, query: sourceQuery.value, tag: sourceTag.value })
      if (!current()) return
      if (!page.success) throw new Error(page.error_code === 'dataset_permission_denied' ? '当前账号无权查看这些资料，请联系管理员核对授权。' : (page.message || '资料来源加载失败'))
      // A deletion can remove the final page. Re-read its new last page, using
      // the same original endpoint and current authorization, never old rows.
      if (offset > 0 && page.documents.length === 0) {
        offset = Math.max(0, Math.floor((page.total - 1) / limit)) * limit
        page = await knowledgeBaseApi.documentDirectory(expectedDataset, { offset, limit, query: sourceQuery.value, tag: sourceTag.value })
        if (!current()) return
        if (!page.success) throw new Error(page.error_code === 'dataset_permission_denied' ? '当前账号无权查看这些资料，请联系管理员核对授权。' : (page.message || '资料来源加载失败'))
      }
      if (page.documents.length > limit) throw new Error('资料来源分页回执超出范围，请刷新重试')
      sourceDirectory.value = page
    } catch (error) {
      if (current()) sourceError.value = errorText(error)
    } finally {
      if (current()) loadingSources.value = false
    }
  }

  async function filterSources(query: string, tag: string): Promise<void> {
    sourceQuery.value = query.trim()
    sourceTag.value = tag.trim()
    offset = 0
    await refreshSources()
  }

  async function pageSources(nextOffset: number, nextLimit = limit): Promise<void> {
    if (!Number.isSafeInteger(nextOffset) || nextOffset < 0 || ![50, 100].includes(nextLimit)) return
    offset = nextOffset
    limit = nextLimit
    await refreshSources()
  }

  return { sourceDirectory, sourceQuery, sourceTag, loadingSources, sourceError, refreshSources, filterSources, pageSources }
}
