<script setup lang="ts">
// 拆分自 AiStoreView.vue 模板（原第 27–182 行）；模板逐字迁移，事件改为 emits，行为不变。
import { artifactLabel, licenseScopeLabel, materialCategoryLabel, type StoreNavId } from './aiStoreTypes'

defineProps<{
  storeNav: StoreNavId
  showAdvancedFilters: boolean
  advancedFilterCount: number
  isPackCollectionNav: boolean
  filters: {
    industry: string
    artifact: string
    materialCategory: string
    licenseScope: string
    securityLevel: string
  }
  facetIndustries: string[]
  facetArtifacts: string[]
  facetMaterialCategories: string[]
  facetLicenseScopes: string[]
  appliedQ: string
  bundleDownloading: boolean
}>()

defineEmits<{
  (e: 'toggle-advanced'): void
  (e: 'set-material-category', v: string): void
  (e: 'set-artifact', v: string): void
  (e: 'set-industry', v: string): void
  (e: 'set-license-scope', v: string): void
  (e: 'set-security-level', v: string): void
  (e: 'reset-filters'): void
  (e: 'download-office-bundle'): void
  (e: 'download-host-foundation-pack'): void
  (e: 'download-workflow-bundle'): void
}>()
</script>
<template>
  <section class="web-market-filters" aria-label="筛选与员工包下载">
    <div class="web-market-filter-actions">
      <button v-if="storeNav === 'office'" type="button" class="btn btn-primary btn-sm" :disabled="bundleDownloading" @click="$emit('download-office-bundle')">{{ bundleDownloading ? '打包中…' : '一键下载办公员工包' }}</button>
      <button v-if="storeNav === 'host_foundation'" type="button" class="btn btn-primary btn-sm" :disabled="bundleDownloading" @click="$emit('download-host-foundation-pack')">{{ bundleDownloading ? '下载中…' : '下载宿主基础员工包' }}</button>
      <button v-if="storeNav === 'workflow'" type="button" class="btn btn-primary btn-sm" :disabled="bundleDownloading" @click="$emit('download-workflow-bundle')">{{ bundleDownloading ? '打包中…' : '一键下载工作流员工包' }}</button>
    <button
      type="button"
      class="store-adv-toggle"
      :aria-expanded="showAdvancedFilters"
      @click="$emit('toggle-advanced')"
    >
      <span>高级筛选</span>
      <span v-if="advancedFilterCount" class="store-adv-toggle__count">{{ advancedFilterCount }}</span>
      <span class="store-adv-toggle__chev" :class="{ open: showAdvancedFilters }">›</span>
    </button>

    <div v-show="showAdvancedFilters" class="store-adv-filters">
      <div
        v-if="!isPackCollectionNav"
        class="filter-block"
      >
        <span class="filter-label">类目</span>
        <div class="chip-row">
          <button type="button" class="chip" :class="{ active: !filters.materialCategory }" @click="$emit('set-material-category', '')">全部</button>
          <button
            v-for="cat in facetMaterialCategories"
            :key="'cat-' + cat"
            type="button"
            class="chip"
            :class="{ active: filters.materialCategory === cat }"
            @click="$emit('set-material-category', cat)"
          >
            {{ materialCategoryLabel(cat) }}
          </button>
        </div>
      </div>
      <div
        v-if="!isPackCollectionNav"
        class="filter-block"
      >
        <span class="filter-label">工件类型</span>
        <div class="chip-row">
          <button type="button" class="chip" :class="{ active: !filters.artifact }" @click="$emit('set-artifact', '')">全部</button>
          <button
            v-for="art in facetArtifacts"
            :key="'art-' + art"
            type="button"
            class="chip"
            :class="{ active: filters.artifact === art }"
            @click="$emit('set-artifact', art)"
          >
            {{ artifactLabel(art) }}
          </button>
        </div>
      </div>
      <div class="filter-block">
        <span class="filter-label">行业</span>
        <div class="chip-row">
          <button type="button" class="chip" :class="{ active: !filters.industry }" @click="$emit('set-industry', '')">全部</button>
          <button
            v-for="ind in facetIndustries"
            :key="'ind-' + ind"
            type="button"
            class="chip"
            :class="{ active: filters.industry === ind }"
            @click="$emit('set-industry', ind)"
          >
            {{ ind }}
          </button>
        </div>
      </div>
      <div class="filter-block">
        <span class="filter-label">授权</span>
        <div class="chip-row">
          <button type="button" class="chip" :class="{ active: !filters.licenseScope }" @click="$emit('set-license-scope', '')">全部</button>
          <button
            v-for="scope in facetLicenseScopes"
            :key="'lic-' + scope"
            type="button"
            class="chip"
            :class="{ active: filters.licenseScope === scope }"
            @click="$emit('set-license-scope', scope)"
          >
            {{ licenseScopeLabel(scope) }}
          </button>
        </div>
      </div>
      <div class="filter-block">
        <span class="filter-label">保密级</span>
        <div class="chip-row">
          <button type="button" class="chip" :class="{ active: !filters.securityLevel }" @click="$emit('set-security-level', '')">全部</button>
          <button type="button" class="chip" :class="{ active: filters.securityLevel === 'personal' }" @click="$emit('set-security-level', 'personal')">个人</button>
          <button type="button" class="chip" :class="{ active: filters.securityLevel === 'enterprise' }" @click="$emit('set-security-level', 'enterprise')">企业</button>
          <button type="button" class="chip" :class="{ active: filters.securityLevel === 'confidential' }" @click="$emit('set-security-level', 'confidential')">保密</button>
        </div>
      </div>
      <button v-if="advancedFilterCount || appliedQ" type="button" class="btn btn-text btn-block" @click="$emit('reset-filters')">清除筛选</button>
    </div>
    </div>
  </section>
</template>
<style scoped>
.web-market-filters { max-width: var(--layout-max); width: 100%; margin: 0 auto; padding: 0 var(--layout-pad-x) 8px; }
.web-market-filter-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.store-adv-toggle { display: inline-flex; align-items: center; gap: 8px; border: 1px solid #e2e8f0; border-radius: 999px; padding: 7px 12px; background: white; color: #475569; cursor: pointer; }
.store-adv-toggle__count { color: #0f766e; }
.store-adv-toggle__chev.open { transform: rotate(90deg); }
.store-adv-filters { flex: 1 1 100%; display: flex; flex-wrap: wrap; align-items: start; gap: 12px; padding: 12px; border: 1px solid #e2e8f0; border-radius: 12px; background: white; }
.filter-block { display: flex; flex-direction: column; gap: 6px; }
.filter-label { font-size: 12px; color: #64748b; }
.chip-row { display: flex; flex-wrap: wrap; gap: 5px; }
.chip { padding: 4px 8px; border: 1px solid #e2e8f0; border-radius: 6px; background: white; color: #475569; cursor: pointer; font-size: 12px; }
.chip.active { background: #e6fbfa; color: #0f766e; border-color: #99f6e4; }
</style>
