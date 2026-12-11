<template>
  <section class="list-view" aria-label="资料来源">
    <div class="list-view__head">
      <div>
        <span class="section-kicker">Sources</span>
        <h3>资料来源</h3>
      </div>
      <span class="source-total">{{ visibleDocuments.length }} / {{ directory ? directory.total : documents.length }} 个来源</span>
    </div>
    <form v-if="directory" class="source-filters" role="search" aria-label="筛选资料来源" @submit.prevent="emit('filter', draftQuery, draftTag)">
      <label>名称或编号<input v-model="draftQuery" type="search" maxlength="256" placeholder="搜索资料名称或编号" /></label>
      <label>标签<input v-model="draftTag" type="text" maxlength="32" placeholder="输入完整标签" /></label>
      <button type="submit" :disabled="loading">筛选</button>
      <button v-if="query || tag" type="button" :disabled="loading" @click="clearFilters">清除筛选</button>
    </form>
    <div v-if="!directory && tags.length" class="tag-filter" aria-label="按标签筛选">
      <button
        v-for="tag in tags"
        :key="tag"
        type="button"
        class="tag-filter__item"
        :class="{ active: activeTag === tag }"
        :aria-pressed="activeTag === tag"
        @click="toggleTag(tag)"
      >
        {{ tag }}
      </button>
      <button v-if="activeTag" type="button" class="tag-filter__clear" @click="activeTag = ''">
        清除
      </button>
    </div>
    <div v-if="loading" class="view-empty" role="status">正在加载资料来源…</div>
    <div v-else-if="error" class="view-empty" role="alert">
      <strong>{{ error }}</strong><button type="button" @click="emit('retry')">重新加载</button>
    </div>
    <div v-else-if="visibleDocuments.length" class="source-list">
      <div v-for="doc in visibleDocuments" :key="doc.document_id || `${doc.source}-${doc.version_label}`" class="source-row">
        <button type="button" class="source-row__select" @click="emit('select', doc)">
          <span class="source-row__icon">
            <FileTypeIcon :name="doc.source" :size="18" />
          </span>
          <span class="source-row__main">
            <strong>{{ doc.source || '未命名资料' }}</strong>
            <span>{{ parserLabel(doc.parser) }} · {{ numberText(doc.text_length) }} 字符</span>
            <span v-if="documentTags(doc).length" class="source-row__tags">
              <em v-for="tag in documentTags(doc)" :key="tag">{{ tag }}</em>
            </span>
          </span>
          <span class="source-row__metric">
            <strong>{{ numberText(doc.chunk_count) }}</strong>
            <span>节点</span>
          </span>
          <span class="source-row__version">{{ doc.version_label || versionLabel(doc.version) }}</span>
          <i class="fa fa-angle-right" aria-hidden="true"></i>
        </button>
        <button
          v-if="doc.document_id"
          type="button"
          class="source-row__delete"
          :disabled="deletingDocumentId === doc.document_id"
          title="删除资料"
          aria-label="删除资料"
          @click="emit('delete', doc)"
        >
          <i :class="deletingDocumentId === doc.document_id ? 'fa fa-circle-o-notch fa-spin' : 'fa fa-trash-o'" aria-hidden="true"></i>
        </button>
      </div>
    </div>
    <div v-else-if="directory && (query || tag)" class="view-empty">
      <strong>没有符合筛选条件的资料</strong><button type="button" @click="clearFilters">查看全部资料</button>
    </div>
    <div v-else-if="documents.length" class="view-empty">
      <i class="fa fa-filter" aria-hidden="true"></i>
      <strong>该标签下没有资料</strong>
      <button type="button" @click="activeTag = ''">查看全部资料</button>
    </div>
    <div v-else class="view-empty">
      <FileTypeIcon :size="20" />
      <strong>还没有资料来源</strong>
      <button type="button" @click="emit('import')">导入第一份资料</button>
    </div>
    <nav v-if="directory && !loading && !error" class="source-pagination" aria-label="资料来源分页">
      <button type="button" :disabled="directory.offset === 0" @click="emit('page', Math.max(0, directory.offset - directory.limit), directory.limit)">上一页</button>
      <span>第 {{ Math.floor(directory.offset / directory.limit) + 1 }} / {{ Math.max(1, Math.ceil(directory.total / directory.limit)) }} 页</span>
      <button type="button" :disabled="!directory.has_more" @click="emit('page', directory.offset + directory.limit, directory.limit)">下一页</button>
      <label>每页<select :value="directory.limit" @change="changePageSize"><option :value="50">50 条</option><option :value="100">100 条</option></select></label>
    </nav>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import FileTypeIcon from '@/components/common/FileTypeIcon.vue'
import type { KnowledgeBaseDocument, KnowledgeDocumentDirectory } from '@/api/knowledgeBase'
import { numberText, parserLabel, versionLabel } from '@/composables/persyKnowledgeFormatters'

const props = defineProps<{
  documents: KnowledgeBaseDocument[]
  deletingDocumentId: string
  directory?: KnowledgeDocumentDirectory
  query?: string
  tag?: string
  loading?: boolean
  error?: string
}>()

const emit = defineEmits<{
  select: [doc: KnowledgeBaseDocument]
  delete: [doc: KnowledgeBaseDocument]
  import: []
  filter: [query: string, tag: string]
  page: [offset: number, limit: number]
  retry: []
}>()

const activeTag = ref('')
const draftQuery = ref(props.query || '')
const draftTag = ref(props.tag || '')
watch(() => [props.query, props.tag], ([query, tag]) => { draftQuery.value = query || ''; draftTag.value = tag || '' })
function clearFilters(): void {
  draftQuery.value = ''
  draftTag.value = ''
  emit('filter', '', '')
}
function changePageSize(event: Event): void {
  emit('page', 0, Number((event.target as HTMLSelectElement).value))
}

function documentTags(doc: KnowledgeBaseDocument): string[] {
  const raw = (doc.metadata || {}).tags
  if (Array.isArray(raw)) {
    return raw.map((tag) => String(tag).trim()).filter(Boolean)
  }
  return typeof raw === 'string' && raw.trim() ? [raw.trim()] : []
}

const tags = computed(() => {
  const seen = new Set<string>()
  for (const doc of props.documents) {
    for (const tag of documentTags(doc)) seen.add(tag)
  }
  return [...seen].sort((left, right) => left.localeCompare(right, 'zh-Hans-CN'))
})

const visibleDocuments = computed(() => {
  if (props.directory || !activeTag.value) return props.documents
  return props.documents.filter((doc) => documentTags(doc).includes(activeTag.value))
})

function toggleTag(tag: string): void {
  activeTag.value = activeTag.value === tag ? '' : tag
}
</script>

<style scoped>
.source-filters, .source-pagination {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  margin: 16px 0;
}
.source-filters label, .source-pagination label { display: flex; align-items: center; gap: 8px; }
.source-filters input, .source-pagination select { min-height: 36px; border: 1px solid var(--xc-color-border); border-radius: 6px; padding: 6px 10px; background: var(--xc-color-surface); }
.source-filters button, .source-pagination button { min-height: 36px; border: 1px solid var(--xc-color-border); border-radius: 6px; padding: 6px 12px; background: var(--xc-color-surface); cursor: pointer; }
.source-filters button:disabled, .source-pagination button:disabled { cursor: default; opacity: .5; }

.section-kicker {
  color: #738179;
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0;
  text-transform: uppercase;
}

.list-view {
  height: 100%;
  overflow: auto;
  padding: 24px 24px 96px;
  background: #f7f9f8;
}

.list-view__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 18px;
}

.list-view__head h3 {
  margin: 2px 0 0;
  color: #17211d;
  font-size: 17px;
  line-height: 1.25;
}

.source-row__icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
  border-radius: 50%;
}

.view-empty button {
  border: 0;
  background: transparent;
  color: #1d6259;
  cursor: pointer;
  font: inherit;
  font-weight: 700;
}

.view-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 220px;
  color: #718078;
  text-align: center;
}

.view-empty > i {
  color: #9aaba2;
  font-size: 28px;
}

.view-empty strong {
  color: #27352f;
  font-size: 14px;
}

.view-empty span {
  font-size: 11px;
}

.source-total {
  color: #718078;
  font-size: 11px;
  font-weight: 700;
}

.source-row__main {
  display: flex;
  min-width: 0;
  flex-direction: column;
}

.tag-filter {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0 0 14px;
}

.tag-filter__item,
.tag-filter__clear {
  padding: 3px 10px;
  border: 1px solid #d2dcd7;
  border-radius: 999px;
  background: #ffffff;
  color: #4c615a;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
}

.tag-filter__item.active {
  border-color: #1d6259;
  background: #e6f2ee;
  color: #1d6259;
}

.tag-filter__clear {
  border-style: dashed;
  color: #8a5a2b;
}

.source-row__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 4px;
}

.source-row__tags em {
  padding: 1px 7px;
  border-radius: 999px;
  background: #eef3f1;
  color: #4c615a;
  font-size: 10px;
  font-style: normal;
  font-weight: 700;
}

.source-row > .fa-angle-right {
  color: #a0aea7;
}

.source-row__delete {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: 1px solid #d2dcd7;
  border-radius: 6px;
  color: #68766f;
  background: #ffffff;
  cursor: pointer;
}

.source-row__delete:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.source-list {
  border-top: 1px solid #dce4e0;
}

.source-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 38px;
  align-items: center;
  gap: 6px;
  width: 100%;
  min-width: 0;
  border-bottom: 1px solid #dce4e0;
}

.source-row__select {
  display: grid;
  grid-template-columns: 38px minmax(0, 1fr) 68px 58px 16px;
  align-items: center;
  gap: 12px;
  width: 100%;
  min-width: 0;
  padding: 13px 8px;
  border: 0;
  background: transparent;
  color: #27352f;
  cursor: pointer;
  text-align: left;
}

.source-row:hover,
.source-row__select:hover {
  background: #eef3f0;
}

.source-row__delete {
  color: #943a34;
}

.source-row__icon {
  width: 34px;
  height: 34px;
  color: #8b4a27;
  background: #f6e6dc;
}

.source-row__main {
  gap: 3px;
}

.source-row__main strong,
.source-row__main span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.source-row__main strong {
  font-size: 13px;
}

.source-row__main span,
.source-row__metric span,
.source-row__version {
  color: #748179;
  font-size: 10px;
}

.source-row__metric {
  text-align: right;
}

.source-row__metric strong,
.source-row__metric span {
  display: block;
}

.source-row__version {
  text-align: center;
}

@media (max-width: 767px) {
  .list-view {
    padding: 60px 12px 82px;
  }

  .list-view__head {
    align-items: flex-start;
    flex-direction: column;
  }

  .source-row {
    grid-template-columns: minmax(0, 1fr) 34px;
    gap: 4px;
  }

  .source-row__select {
    grid-template-columns: 34px minmax(0, 1fr) 48px 14px;
    gap: 8px;
  }

  .source-row__version {
    display: none;
  }

  .source-row__metric {
    min-width: 0;
  }
}
</style>
