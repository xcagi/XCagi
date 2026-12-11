<template>
  <div class="sidebar">
    <div class="sidebar-header">
      <div class="sidebar-brand" aria-label="品牌与标题">
        <img class="sidebar-brand-logo" :src="sidebarLogoSrc" height="40" alt="XC" decoding="async" @error="onSidebarLogoError" />
        <div class="sidebar-brand-text">
          <h4>{{ sidebarBrandTitle }}</h4>
          <small style="opacity: 0.7">{{ sidebarBrandSubtitle }}</small>
        </div>
      </div>
    </div>
    <nav
      ref="sidebarMenuRef"
      class="sidebar-menu"
      data-tour="sidebar-menu"
      :class="{ 'reorder-enabled': sidebarLayoutStore.reorderEnabled, 'is-dragging': draggingKey }"
      aria-label="主导航"
    >
      <template v-for="section in menuSections" :key="section.id">
        <button
          v-if="section.label"
          type="button"
          class="menu-item sidebar-section-toggle"
          :aria-expanded="openSections.has(section.id)"
          :class="{ active: section.id === activeSection }"
          @click="toggleSection(section.id)"
          @keydown="onMenuItemKeydown"
        >
          <span class="menu-item-icon" aria-hidden="true"><i class="fa" :class="section.iconClass"></i></span>
          <span>{{ section.label }}</span>
          <i class="fa sidebar-section-chevron" :class="openSections.has(section.id) ? 'fa-angle-up' : 'fa-angle-down'" aria-hidden="true"></i>
        </button>
        <component
          :is="draggingKey ? TransitionGroup : 'div'"
          v-bind="draggingKey ? { name: 'sidebar-menu-shift', tag: 'div' } : {}"
          v-if="!section.label || openSections.has(section.id)"
          :class="{ 'sidebar-section-content': section.label }"
          :data-reorder-section="section.label ? section.id : undefined"
          class="sidebar-menu-shift-wrap"
        >
          <SidebarMenuItem
            v-for="item in section.items"
            :key="item.key"
            v-memo="[
              item.key,
              item.name,
              activeView === item.key || activeParentKeys.has(item.key),
              item.children?.length ? (item.children.find((child) => child.key === activeView)?.key ?? '') : '',
              expandedKeys.has(item.key),
              pressingKey === item.key,
              draggingKey === item.key,
              dragOverKey,
            ]"
            :item="item"
            :active-view="activeView"
            :is-active="activeView === item.key || activeParentKeys.has(item.key)"
            :has-active-child="activeParentKeys.has(item.key)"
            :is-expanded="expandedKeys.has(item.key)"
            :is-pressing="pressingKey === item.key"
            :is-dragging="draggingKey === item.key"
            :long-press-ms="LONG_PRESS_MS"
            :im-unread-total="imUnreadTotal"
            @parent-click="onParentMenuClick(item)"
            @select-view="selectView"
            @reorder-pointer-down="onReorderPointerDown($event, item.key, showAdminSections ? section.id : undefined)"
            @keydown="onMenuItemKeydown"
          />
        </component>
      </template>
    </nav>
    <div v-if="!showAdminSections" class="sidebar-menu-bottom" role="navigation" aria-label="系统">
      <button
        class="menu-item"
        type="button"
        :class="{
          active: activeView === settingsMenuItem.key,
        }"
        :data-view="settingsMenuItem.key"
        :data-tour="`sidebar-${settingsMenuItem.key}`"
        :aria-label="settingsMenuItem.name"
        :aria-current="activeView === settingsMenuItem.key ? 'page' : undefined"
        :title="settingsMenuItem.description ? `${settingsMenuItem.name} · ${settingsMenuItem.description}` : settingsMenuItem.name"
        @click="selectView(settingsMenuItem.key)"
      >
        <span class="menu-item-icon" aria-hidden="true">
          <i class="fa" :class="settingsMenuItem.iconClass"></i>
        </span>
        <span>{{ settingsMenuItem.name }}</span>
      </button>
    </div>
    <div class="sidebar-footer">
      <div class="sidebar-status-mods-row">
        <div class="status-indicator">
          <button
            type="button"
            class="runtime-health-button"
            :title="`${runtimeHealth.detail}；${runtimeHealthCheck.title}`"
            :aria-label="`${runtimeHealth.text}，${runtimeHealthCheck.text}，打开系统设置`"
            @click="selectView(settingsMenuItem.key)"
          >
            <span class="status-dot" :class="runtimeHealth.tone" aria-hidden="true"></span>
            <span class="runtime-health-labels">
              <span role="status">{{ runtimeHealth.text }}</span>
              <time v-if="runtimeHealthCheck.iso" :datetime="runtimeHealthCheck.iso">{{ runtimeHealthCheck.text }}</time>
              <span v-else class="runtime-health-unchecked">{{ runtimeHealthCheck.text }}</span>
            </span>
          </button>
          <template v-if="modelServiceAbnormal">
            <button
              type="button"
              class="btn btn-secondary btn-sm runtime-health-action"
              title="重新请求最近失败的一轮模型回复"
              @click.stop="retryLastFailedTurn"
            >
              重试本轮
            </button>
            <button
              type="button"
              class="btn btn-secondary btn-sm runtime-health-action"
              title="前往系统设置切换模型"
              @click.stop="selectView(settingsMenuItem.key)"
            >
              切换模型
            </button>
          </template>
          <DesktopAppUpdatePrompt />
          <span
            v-if="adminDeployStatusText"
            class="sidebar-update-chip"
            :class="`is-${adminDeployStatusTone}`"
            :title="adminDeployStatusTitle"
          >
            {{ adminDeployStatusText }}
          </span>
          <span
            v-if="entitlementSyncStatusText"
            class="sidebar-update-chip"
            :class="`is-${entitlementSyncStatusTone}`"
            :title="entitlementSyncStatusTitle"
          >
            {{ entitlementSyncStatusText }}
          </span>
        </div>
        <div v-if="sidebarFooterMetaVisible" class="sidebar-footer-meta">
          <div
            v-if="primaryModChip && !isAdminConsoleSpa()"
            class="sidebar-mods-badges"
            :title="primaryModChip.fullName"
            aria-label="已加载扩展模块"
          >
            <span class="sidebar-mod-chip">{{ primaryModChip.shortLabel }}</span>
          </div>
          <span v-if="sidebarAppVersionText" class="sidebar-version-chip" :title="sidebarAppVersionTitle">
            {{ sidebarAppVersionText }}
          </span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
/**
 * Facade：侧边栏装配入口（实现拆分至 sidebar/ 子模块与 Sidebar.css，行为与拆分前一致）。
 */
import { TransitionGroup, computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useIndustryStore } from '@/stores/industry'
import { useSidebarLayoutStore } from '@/stores/sidebarLayout'
import { useModsStore } from '@/stores/mods'
import { isAdminConsoleSpa } from '@/utils/adminConsoleUrl'
import { ADMIN_SIDEBAR_SECTIONS } from '@/constants/adminOperatorNav'
import { useAccountProfileStore } from '@/stores/accountProfile'
import { SETTINGS_MENU_ITEM, sidebarLayoutSeedKeys } from '@/constants/coreMenuCatalog'
import { useVisibleNavItems } from '@/composables/useVisibleNavItems'
import { useImUnreadBadge } from '@/composables/useImUnreadBadge'
import SidebarMenuItem from '@/components/SidebarMenuItem.vue'
import DesktopAppUpdatePrompt from '@/components/DesktopAppUpdatePrompt.vue'
import { useSidebarBrand } from './sidebar/useSidebarBrand'
import { useSidebarAppVersion } from './sidebar/useSidebarAppVersion'
import { useSidebarAdminDeployStatus } from './sidebar/useSidebarAdminDeployStatus'
import { useSidebarEntitlementSync } from './sidebar/useSidebarEntitlementSync'
import { useSidebarMenuReorder } from './sidebar/useSidebarMenuReorder'
import { prefetchShellRouteChunks } from '@/utils/shellRoutePrefetch'

const { imUnreadTotal } = useImUnreadBadge()

const props = defineProps({
  activeView: {
    type: String,
    required: true,
  },
})

const emit = defineEmits(['change-view'])
const router = useRouter()

const industryStore = useIndustryStore()
const sidebarLayoutStore = useSidebarLayoutStore()
const modsStore = useModsStore()
const { menuItems, visibleNavItems: _visibleNavItems } = useVisibleNavItems()

const {
  sidebarLogoSrc,
  onSidebarLogoError,
  sidebarBrandTitle,
  sidebarBrandSubtitle,
  primaryModChip,
} = useSidebarBrand()

const {
  shouldShowAdminDeployStatus,
  adminDeployStatusTone,
  adminDeployStatusText,
  adminDeployStatusTitle,
  refreshAdminDeployStatus,
  stopAdminDeployStatusPolling,
  syncAdminDeployStatusPolling,
} = useSidebarAdminDeployStatus()

const { sidebarAppVersionText, sidebarAppVersionTitle, runtimeHealth, runtimeHealthCheck, startHealthPolling, stopHealthPolling } = useSidebarAppVersion({
  shouldShowAdminDeployStatus,
})

const {
  entitlementSyncStatusTone,
  entitlementSyncStatusText,
  entitlementSyncStatusTitle,
  stopEntitlementSyncPolling,
  syncEntitlementSyncPolling,
  clearEntitlementSyncNoticeTimer,
} = useSidebarEntitlementSync()

const sidebarMenuRef = ref(null)
const expandedKeys = ref(new Set())

const {
  LONG_PRESS_MS,
  pressingKey,
  draggingKey,
  dragOverKey,
  displayMenuItems,
  onReorderPointerDown,
  clearReorderGesture,
} = useSidebarMenuReorder({ sidebarLayoutStore, menuItems, sidebarMenuRef })

const sidebarFooterMetaVisible = computed(
  () => Boolean(sidebarAppVersionText.value) || Boolean(primaryModChip.value && !isAdminConsoleSpa()),
)

const settingsMenuItem = computed(() => {
  const row = _visibleNavItems.value.find((n) => n.key === SETTINGS_MENU_ITEM.key)
  return {
    key: SETTINGS_MENU_ITEM.key,
    name: row?.name || SETTINGS_MENU_ITEM.name,
    iconClass: SETTINGS_MENU_ITEM.iconClass,
    description: SETTINGS_MENU_ITEM.description,
  }
})

const accountProfileStore = useAccountProfileStore()
const showAdminSections = computed(() => isAdminConsoleSpa() && accountProfileStore.isAdminAccount)
const menuSections = computed(() => {
  if (!showAdminSections.value) return [{ id: 'main', items: displayMenuItems.value }]
  const sections = ADMIN_SIDEBAR_SECTIONS.map(section => ({ ...section, items: [] }))
  const system = sections.find(section => section.id === 'system')
  for (const item of [...displayMenuItems.value, settingsMenuItem.value]) {
    const section = sections.find(section => section.keys.includes(item.key)) || system
    section.items.push(item.key === 'chat' ? { ...item, name: section.label, description: '找小X办事、查看任务进度' } : item)
  }
  // 对话直接进入原路由，其余分区可以单独展开。
  return sections.filter(section => section.items.length).map(section =>
    section.id === 'chat' ? { ...section, label: '' } : section,
  )
})

const openSections = ref(new Set())
const activeSection = computed(() => menuSections.value.find(section =>
  section.items.some(item => item.key === props.activeView || item.children?.some(child => child.key === props.activeView)),
)?.id)
watch([activeSection, () => props.activeView], ([id]) => {
  if (id) openSections.value.add(id)
}, { immediate: true })

function toggleSection(id) {
  if (openSections.value.has(id)) openSections.value.delete(id)
  else openSections.value.add(id)
}

/** 模型服务异常时在徽标旁给出可执行入口，而不是只显示提示。 */
const modelServiceAbnormal = computed(() => runtimeHealth.value.text === '模型服务异常')
const retryLastFailedTurn = () => {
  window.dispatchEvent(new CustomEvent('xcagi:retry-last-failed-turn'))
}

const activeParentKeys = computed(() => {
  const view = props.activeView
  const parents = new Set()
  for (const item of menuItems.value) {
    if (item.children?.some((child) => child.key === view)) {
      parents.add(item.key)
    }
  }
  return parents
})

let queuedViewKey = ''
let viewFlushQueued = false
let lastViewKey = ''
let lastViewAt = 0

const selectView = (key) => {
  if (draggingKey.value) return
  const normalized = String(key || '').trim()
  if (!normalized || (normalized === lastViewKey && Date.now() - lastViewAt < 80)) return
  // 只去重紧邻的同入口连点；快速切换不同页面仍保留最后一个选择。
  queuedViewKey = normalized
  if (viewFlushQueued) return
  viewFlushQueued = true
  queueMicrotask(() => {
    viewFlushQueued = false
    const nextKey = queuedViewKey
    queuedViewKey = ''
    if (!nextKey) return
    lastViewKey = nextKey
    lastViewAt = Date.now()
    emit('change-view', nextKey)
  })
}

/** 有子菜单的父项：进入父路由（如 other-tools → 员工工作流管理）并展开子菜单 */
const onParentMenuClick = (item) => {
  if (!item.children?.length) {
    selectView(item.key)
    return
  }
  if (!expandedKeys.value.has(item.key)) {
    const next = new Set(expandedKeys.value)
    next.add(item.key)
    expandedKeys.value = next
  }
  selectView(item.key)
}

watch(
  [() => props.activeView, menuItems],
  ([viewKey]) => {
    if (!viewKey) return
    for (const item of menuItems.value) {
      if (item.children?.length && item.children.some((c) => c.key === viewKey)) {
        if (!expandedKeys.value.has(item.key)) {
          const next = new Set(expandedKeys.value)
          next.add(item.key)
          expandedKeys.value = next
        }
      }
    }
  },
  { immediate: true },
)

function onMenuItemKeydown(event) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
  const buttons = [...sidebarMenuRef.value.querySelectorAll('button.menu-item:not(.submenu-item)')]
  const idx = buttons.indexOf(event.currentTarget)
  if (idx < 0) return
  event.preventDefault()
  const last = buttons.length - 1
  const next = { ArrowDown: Math.min(last, idx + 1), ArrowUp: Math.max(0, idx - 1), Home: 0, End: last }
  buttons[next[event.key]].focus()
}

onMounted(async () => {
  const root = document.getElementById('app')
  // Prefetch steals the six HTTP/1 connections from the page that is still starting.
  // Sidebar can be mounted without a router (component tests, embedded shells).
  // Never schedule prefetch with an undefined router.
  if (router && !isAdminConsoleSpa()) {
    if (!root || root.dataset.startupReady === 'true') prefetchShellRouteChunks(router)
    else window.addEventListener('xcagi:startup-ready', () => prefetchShellRouteChunks(router), { once: true })
  }
  startHealthPolling()
  window.addEventListener('xcagi:admin-deploy-updated', refreshAdminDeployStatus)
  sidebarLayoutStore.initialize(sidebarLayoutSeedKeys())
  if (!industryStore.isLoaded) {
    try {
      await industryStore.initialize()
    } catch (_e) {
      // ignore initialize failures and keep fallback labels
    }
  }
  if (!modsStore.isLoaded) {
    void modsStore.initialize()
  }
  syncAdminDeployStatusPolling()
  syncEntitlementSyncPolling()
})

onBeforeUnmount(() => {
  stopHealthPolling()
  clearReorderGesture()
  stopAdminDeployStatusPolling()
  stopEntitlementSyncPolling()
  clearEntitlementSyncNoticeTimer()
  window.removeEventListener('xcagi:admin-deploy-updated', refreshAdminDeployStatus)
})
</script>

<style scoped src="./Sidebar.css"></style>
