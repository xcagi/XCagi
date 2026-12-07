<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import DeveloperTokensPanel from './DeveloperTokensPanel.vue'
import DeveloperWebhooksPanel from './DeveloperWebhooksPanel.vue'
import DeveloperDocsPanel from './DeveloperDocsPanel.vue'

type TabKey = 'tokens' | 'webhooks' | 'docs'

const route = useRoute()
const router = useRouter()

const activeTab = computed<TabKey>(() => {
  const tab = route.query.tab
  return tab === 'webhooks' || tab === 'docs' ? tab : 'tokens'
})

function selectTab(tab: TabKey): void {
  if (activeTab.value === tab) return
  void router.replace({ query: { ...route.query, tab }, hash: route.hash })
}

interface TabDef {
  key: TabKey
  label: string
  description: string
  ready: boolean
}

const tabs = computed<TabDef[]>(() => [
  {
    key: 'tokens',
    label: 'API Token',
    description: '创建或吊销受 scope 和资源授权约束的访问令牌',
    ready: true,
  },
  {
    key: 'webhooks',
    label: 'Webhook 订阅',
    description: '管理事件订阅、测试投递与查看投递记录',
    ready: true,
  },
  {
    key: 'docs',
    label: 'API 文档',
    description: '查看 OpenAPI、接入手册与可运行的 HTTP 示例',
    ready: true,
  },
])

const activeMeta = computed(() => tabs.value.find((t) => t.key === activeTab.value)!)
</script>

<template>
  <main class="dev-portal">
    <header class="dev-portal__head">
      <div>
        <h1 class="dev-portal__title">开发者工作台</h1>
        <p class="dev-portal__subtitle">
          {{ activeMeta.description }}
        </p>
      </div>
      <div class="dev-portal__actions">
        <a class="dev-portal__doc-link" href="/developer.html">开发者中心</a>
        <a class="dev-portal__doc-link" href="/docs" target="_blank" rel="noopener noreferrer">Swagger UI ↗</a>
      </div>
    </header>

    <nav class="dev-portal__tabs" aria-label="开发者工作台功能">
      <button
        v-for="t in tabs"
        :key="t.key"
        type="button"
        class="dev-portal__tab"
        :class="{
          'dev-portal__tab--active': activeTab === t.key,
          'dev-portal__tab--coming': !t.ready,
        }"
        :aria-pressed="activeTab === t.key"
        @click="selectTab(t.key)"
      >
        <span>{{ t.label }}</span>
        <span v-if="!t.ready" class="dev-portal__chip">即将上线</span>
      </button>
    </nav>

    <section class="dev-portal__body">
      <DeveloperTokensPanel v-if="activeTab === 'tokens'" />

      <DeveloperWebhooksPanel v-else-if="activeTab === 'webhooks'" />

      <DeveloperDocsPanel v-else-if="activeTab === 'docs'" />
    </section>
  </main>
</template>

<style scoped>
.dev-portal {
  max-width: 980px;
  margin: 0 auto;
  padding: 32px 24px 48px;
  color: rgba(248, 250, 252, 0.92);
}

.dev-portal__head {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 16px;
  margin-bottom: 18px;
}

.dev-portal__title {
  margin: 0;
  font-size: 26px;
  font-weight: 700;
  color: #ffffff;
}

.dev-portal__subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: rgba(255, 255, 255, 0.55);
}

.dev-portal__actions { display: flex; flex-wrap: wrap; gap: 8px; }

.dev-portal__doc-link {
  font-size: 13px;
  color: #c7d2fe;
  text-decoration: none;
  border: 1px solid rgba(165, 180, 252, 0.35);
  padding: 6px 12px;
  border-radius: 8px;
  background: rgba(129, 140, 248, 0.12);
}

.dev-portal__doc-link:hover {
  background: rgba(129, 140, 248, 0.22);
}

.dev-portal__tabs {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  margin-bottom: 24px;
}

.dev-portal__tab {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  background: transparent;
  border: 0;
  padding: 10px 16px;
  font-size: 14px;
  color: rgba(255, 255, 255, 0.5);
  cursor: pointer;
  border-bottom: 2px solid transparent;
  margin-bottom: -1px;
}

.dev-portal__tab:hover {
  color: rgba(255, 255, 255, 0.9);
}

.dev-portal__tab--active {
  color: #a5b4fc;
  border-bottom-color: #6366f1;
  font-weight: 600;
}

.dev-portal__tab--coming {
  color: rgba(255, 255, 255, 0.35);
}

.dev-portal__chip {
  font-size: 10px;
  background: rgba(234, 179, 8, 0.15);
  color: #fbbf24;
  padding: 1px 6px;
  border-radius: 999px;
  letter-spacing: 0.04em;
}

.dev-portal__body {
  min-height: 60vh;
}

.dev-portal__placeholder {
  background: rgba(255, 255, 255, 0.04);
  border: 1px dashed rgba(255, 255, 255, 0.12);
  padding: 32px;
  border-radius: 10px;
  color: rgba(255, 255, 255, 0.55);
  text-align: center;
}

.dev-portal__placeholder h2 {
  margin: 0 0 6px;
  font-size: 18px;
  color: #ffffff;
}

.dev-portal__placeholder p {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
}
@media (max-width: 600px) {
  .dev-portal { padding: 20px 14px 32px; }
  .dev-portal__head { align-items: flex-start; flex-direction: column; }
  .dev-portal__tab { padding-inline: 10px; }
}
</style>
