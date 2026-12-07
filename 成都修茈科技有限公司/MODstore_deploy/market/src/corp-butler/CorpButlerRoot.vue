<template>
  <Teleport to="body">
    <div
      class="butler-float-root butler-float-root--corp"
      :class="{
        'butler-float-root--contact-page': isContactPage,
        'butler-float-root--speaking': introSpeaking,
      }"
    >
      <AgentPermissionDialog v-if="showPermissionDialog" corp-mode :advisor-mode="isAdvisorPage" @agree="onConsentAgreed" @dismiss="agentStore.dismissLater()" />

      <FloatingAgentBall v-if="!isAdvisorPage" :is-speaking="introSpeaking" force-light corp-mode />
      <Transition name="panel-pop">
        <FloatingAgentPanel
          v-if="isOpen && !isAdvisorPage"
          corp-mode
          :handle-input="handleInput"
          :run-intake-task="runIntakeTask"
          @proactive-intro-change="onProactiveIntroChange"
        />
      </Transition>

      <CorpContactIntakeModal v-if="showMobileContactIntake" />
      <!-- 中文字幕仅官网小C；软件工作台/桌面不挂 -->
      <TtsSubtitleOverlay />
    </div>
  </Teleport>
  <Teleport v-if="isAdvisorPage" to="#xc-career-advisor">
    <section class="career-advisor-chat" aria-label="小X职业顾问">
      <div v-if="agentStore.messages.length" class="career-advisor-messages" role="log" aria-label="咨询记录" aria-live="polite">
        <article v-for="msg in agentStore.messages" :key="msg.id" :class="['career-advisor-message', 'career-advisor-message--' + msg.role]">
          <strong>{{ msg.role === 'user' ? '你' : '小X' }}</strong>
          <p>{{ msg.isLoading ? '正在思考…' : msg.content }}</p>
          <button v-if="msg.role === 'assistant' && !msg.isLoading && !msg.isError && msg.content"
            type="button" class="btn" @click="reviewAdvisorPlan(msg.content)">用这条回复整理需求</button>
        </article>
      </div>
      <div v-else class="career-advisor-quick">
        <button v-for="prompt in advisorPrompts" :key="prompt" type="button" @click="advisorDraft = prompt">{{ prompt }}</button>
      </div>
      <form class="career-advisor-form" @submit.prevent="submitAdvisor">
        <label for="career-advisor-input" class="career-advisor-label">你的行业、工作或业务难题</label>
        <textarea id="career-advisor-input" v-model="advisorDraft" maxlength="2000" rows="3" placeholder="例如：我是电商卖家，想减少每天处理订单的时间。" :disabled="agentStore.isLoading"></textarea>
        <button class="btn btn-primary" type="submit" :disabled="agentStore.isLoading || !advisorDraft.trim()">发送</button>
      </form>
      <p class="career-advisor-note">请勿提交密码、验证码或客户隐私。推荐以正式市场目录为准。</p>
      <form v-if="reviewingPlan" class="career-advisor-form" @submit.prevent="transferAdvisorPlan">
        <label for="advisor-plan-summary" class="career-advisor-label">要带入企业需求表的方案摘要</label>
        <textarea id="advisor-plan-summary" ref="planInput" v-model="planSummary" maxlength="2000" rows="5"></textarea>
        <button type="submit" class="btn btn-primary"
          :disabled="!planSummary.trim() || planSummary.trim().length > 2000">确认并填写需求表</button>
        <small class="career-advisor-label">{{ planSummary.trim().length }} / 2000 字</small>
        <p v-if="handoffError" role="alert" class="career-advisor-label">{{ handoffError }}</p>
      </form>
      <a v-if="agentStore.messages.length" class="btn" href="/contact.html">直接填写需求表</a>
    </section>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { useAgentStore } from '../stores/agent'
import { saveCorpBallPosition } from './corpBallPosition'
import { isCorpMobileViewport } from './corpViewport'
import { useCorpAgentEngine } from '../composables/agent/useCorpAgentEngine'
import { isContactPagePath } from '../content/siteKnowledge'
import type { QuickAction } from '../content/siteKnowledge'
import {
  buildCorpPageIntroScript,
  hasIntroducedPageThisSession,
  isCorpProactiveIntroEnabled,
  markPageIntroduced,
  prefersReducedMotion,
  speakCorpIntro,
  stopCorpIntroSpeech,
} from './corpPageIntro'
import AgentPermissionDialog from '../components/floating-agent/AgentPermissionDialog.vue'
import FloatingAgentBall from '../components/floating-agent/FloatingAgentBall.vue'
import FloatingAgentPanel from '../components/floating-agent/FloatingAgentPanel.vue'
import CorpContactIntakeModal from '../components/floating-agent/CorpContactIntakeModal.vue'
import TtsSubtitleOverlay from '../components/TtsSubtitleOverlay.vue'

const agentStore = useAgentStore()
const { isOpen, showPermissionDialog, position } = storeToRefs(agentStore)
const { handleInput: engineHandleInput, runIntakeTask: engineRunIntakeTask } = useCorpAgentEngine()
const pendingIntakeAction = ref<QuickAction | null>(null)
const introSpeaking = ref(false)
const isAdvisorPage = Boolean(document.getElementById('xc-career-advisor')) && /^\/solutions(?:\.html)?\/?$/i.test(location.pathname)
const advisorDraft = ref('')
const advisorPrompts = ['我是企业老板', '我是电商卖家', '我想降低经营成本', '我想招聘AI员工']
const reviewingPlan = ref(false)
const planSummary = ref('')
const planInput = ref<HTMLTextAreaElement | null>(null)
const handoffError = ref('')

async function reviewAdvisorPlan(content: string) {
  planSummary.value = content
  reviewingPlan.value = true
  handoffError.value = ''
  await nextTick()
  planInput.value?.focus()
}

function transferAdvisorPlan() {
  const summary = planSummary.value.trim()
  if (!summary || summary.length > 2000) return
  try {
    const id = window.crypto.randomUUID()
    const record = { id, summary, createdAt: Date.now() }
    window.sessionStorage.setItem('xc-advisor-intake-v1', JSON.stringify(record))
    window.location.assign('/contact.html?source=solutions#advisor-' + id)
  } catch {
    handoffError.value = '浏览器无法带入草稿。可复制摘要，再选择直接填写需求表。'
  }
}

async function submitAdvisor() {
  const message = advisorDraft.value.trim()
  if (!message || agentStore.isLoading) return
  if (!agentStore.consentGiven) {
    agentStore.openPanel()
    return
  }
  advisorDraft.value = ''
  await engineHandleInput(message)
}
let introTimer: number | null = null
let introSeq = 0

function clipForSpeech(text: string, max = 480): string {
  const t = String(text || '')
    .replace(/\s+/g, ' ')
    .trim()
  if (t.length <= max) return t
  return `${t.slice(0, Math.max(0, max - 1))}…`
}

async function speakAssistantReply(): Promise<void> {
  if (typeof window === 'undefined') return
  if (prefersReducedMotion()) return
  const last = agentStore.messages[agentStore.messages.length - 1]
  if (!last || last.role !== 'assistant' || last.isLoading) return
  const text = clipForSpeech(last.content || '')
  if (!text || text === '…') return

  stopCorpIntroSpeech()
  const seq = ++introSeq
  introSpeaking.value = true
  agentStore.setMode('speaking')
  try {
    await speakCorpIntro(text)
  } finally {
    if (seq === introSeq) {
      introSpeaking.value = false
      if (agentStore.mode === 'speaking') agentStore.setMode('idle')
    }
  }
}

async function handleInput(
  text: string,
  opts?: { skipUserInsert?: boolean; withScreenshot?: boolean; imageDataUrl?: string | null },
): Promise<void> {
  stopCorpIntroSpeech()
  introSpeaking.value = false
  await engineHandleInput(text, opts)
  await speakAssistantReply()
}

async function runIntakeTask(action: QuickAction): Promise<void> {
  stopCorpIntroSpeech()
  introSpeaking.value = false
  await engineRunIntakeTask(action)
  await speakAssistantReply()
}

function flushPendingIntakeFill() {
  const action = pendingIntakeAction.value
  if (!action) return
  pendingIntakeAction.value = null
  agentStore.openPanel()
  void runIntakeTask(action)
}

async function runProactivePageIntro(reason: 'consent' | 'page') {
  if (typeof window === 'undefined') return
  if (!agentStore.consentGiven) return
  if (!isCorpProactiveIntroEnabled()) return

  const pathname = window.location.pathname || '/'
  const { pageId, text } = buildCorpPageIntroScript(pathname)
  if (reason === 'page' && hasIntroducedPageThisSession(pageId)) return
  if (!text) return

  markPageIntroduced(pageId)

  // 主动介绍：只播 TTS + 底部中文字幕，不强制拉开聊天面板（面板像工作台会显「错」）
  const last = agentStore.messages[agentStore.messages.length - 1]
  if (!(last && last.role === 'assistant' && last.content === text)) {
    agentStore.addMessage({
      id: `corp-intro-${pageId}-${Date.now()}`,
      role: 'assistant',
      content: text,
      timestamp: Date.now(),
    })
  }

  const seq = ++introSeq
  introSpeaking.value = true
  try {
    await speakCorpIntro(text)
  } finally {
    if (seq === introSeq) introSpeaking.value = false
  }
}

function scheduleProactiveIntro(reason: 'consent' | 'page', delayMs = 600) {
  if (introTimer != null) {
    window.clearTimeout(introTimer)
    introTimer = null
  }
  introTimer = window.setTimeout(() => {
    introTimer = null
    void runProactivePageIntro(reason)
  }, delayMs)
}

function onConsentAgreed() {
  agentStore.grantConsent()
  flushPendingIntakeFill()
  if (isAdvisorPage) {
    void submitAdvisor()
  } else {
    scheduleProactiveIntro('consent', 480)
  }
}

function onProactiveIntroChange(enabled: boolean) {
  if (!enabled) {
    stopCorpIntroSpeech()
    introSpeaking.value = false
  }
}

/** 联系页右侧是问卷主栏，管家改锚定左下角避免遮挡选项 */
const isContactPage = computed(() => {
  if (typeof window === 'undefined') return false
  const p = window.location.pathname
  return /\/contact(?:\.html)?\/?$/i.test(p)
})

const isMobileViewport = ref(isCorpMobileViewport())

const showMobileContactIntake = computed(() => isContactPage.value && isMobileViewport.value)

function onMobileMqChange() {
  isMobileViewport.value = isCorpMobileViewport()
}

function onViewportResize() {
  const p = saveCorpBallPosition(position.value.x, position.value.y)
  agentStore.savePosition(p.x, p.y)
}

function onIntakeAssist(ev: Event) {
  const detail = (ev as CustomEvent<{ message?: string; prompt?: string; filled?: boolean }>).detail || {}
  if (detail.filled) {
    if (agentStore.consentGiven) {
      agentStore.openPanel()
    }
    return
  }
  const action: QuickAction = {
    label: 'AI 一键填单',
    task: 'intake_fill',
    message: detail.message || '请根据公司与系统类型预填需求问卷',
  }
  if (detail.prompt?.trim()) {
    action.payload = { prompt: detail.prompt.trim() }
  }
  if (!agentStore.consentGiven) {
    pendingIntakeAction.value = action
    agentStore.showPermissionDialog = true
    return
  }
  agentStore.openPanel()
  void runIntakeTask(action)
}

function tryAutoOpenMobileContactButler() {
  if (typeof window === 'undefined') return
  if (!isContactPagePath(window.location.pathname)) return
  if (!isCorpMobileViewport()) return
  try {
    if (sessionStorage.getItem('xc-contact-butler-intro-v2') === '1') return
    sessionStorage.setItem('xc-contact-butler-intro-v2', '1')
  } catch {
    return
  }
  window.setTimeout(() => {
    agentStore.openPanel()
  }, 700)
}

onMounted(() => {
  window.addEventListener('resize', onViewportResize)
  window.addEventListener('xc-corp-intake-assist', onIntakeAssist)
  const mq = window.matchMedia('(max-width: 960px)')
  mq.addEventListener('change', onMobileMqChange)
  tryAutoOpenMobileContactButler()
  // 已同意且开启主动介绍：进页后自动讲一嘴（每页每会话一次）
  if (!isAdvisorPage && agentStore.consentGiven && isCorpProactiveIntroEnabled()) {
    scheduleProactiveIntro('page', 900)
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onViewportResize)
  window.removeEventListener('xc-corp-intake-assist', onIntakeAssist)
  window.matchMedia('(max-width: 960px)').removeEventListener('change', onMobileMqChange)
  if (introTimer != null) window.clearTimeout(introTimer)
  stopCorpIntroSpeech()
  introSpeaking.value = false
})
</script>

<style>
/* 仅官网解决方案页：沿用官网按钮、容器、字体及主题。 */
.career-advisor-chat { max-width: 760px; margin: 32px auto; text-align: left; }
.career-advisor-quick { display: flex; flex-wrap: wrap; justify-content: center; gap: 10px; margin: 20px 0; }
.career-advisor-quick button { font: inherit; color: inherit; background: transparent; border: 1px solid #deddd9; border-radius: 999px; padding: 9px 15px; cursor: pointer; }
.career-advisor-form { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: end; gap: 12px; padding: 18px; border: 1px solid #deddd9; border-radius: 20px; }
.career-advisor-label { grid-column: 1 / -1; font-size: 0.875rem; }
.career-advisor-form textarea { min-width: 0; width: 100%; resize: vertical; background: transparent; border: 0; font: inherit; color: inherit; padding: 8px; }
.career-advisor-form textarea:focus-visible, .career-advisor-quick button:focus-visible { outline: 2px solid currentColor; outline-offset: 3px; }
.career-advisor-messages { max-height: 55vh; overflow-y: auto; display: flex; flex-direction: column; gap: 16px; padding: 8px 0 20px; }
.career-advisor-message { padding: 14px 18px; border: 1px solid #deddd9; border-radius: 16px; max-width: 90%; overflow-wrap: anywhere; }
.career-advisor-message--user { align-self: flex-end; }
.career-advisor-message p { white-space: pre-wrap; margin: 6px 0 0; }
.career-advisor-note { font-size: 0.8rem; opacity: .75; }
.career-advisor-note { margin-top: 12px; }
@media (max-width: 600px) { .career-advisor-form { grid-template-columns: 1fr; } .career-advisor-form button { justify-self: end; } }
.panel-pop-enter-active {
  transition: all 0.22s cubic-bezier(0.34, 1.56, 0.64, 1);
}
.panel-pop-leave-active {
  transition: all 0.18s ease;
}
.panel-pop-enter-from,
.panel-pop-leave-to {
  opacity: 0;
  transform: scale(0.92) translateY(8px);
}

/* Teleport 到 body 后仅作包装，不铺满视口 */
.butler-float-root--corp {
  --corp-ball-bottom: 24px;
  --corp-ball-w: 72px;
  --corp-ball-h: 88px;
  --corp-panel-gap: 10px;
  position: relative;
  z-index: 20000;
  pointer-events: none;
}

.butler-float-root--corp .butler-ball,
.butler-float-root--corp .butler-panel,
.butler-float-root--corp .perm-overlay {
  pointer-events: auto !important;
}

.butler-float-root--corp .butler-panel.butler-panel--corp-anchor {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.butler-float-root--corp.butler-float-root--speaking .butler-ball__logo-wrap {
  animation: corp-ball-pulse 1.1s ease-in-out infinite;
}

@keyframes corp-ball-pulse {
  0%,
  100% {
    transform: scale(1);
    filter: drop-shadow(0 0 0 transparent);
  }
  50% {
    transform: scale(1.06);
    filter: drop-shadow(0 0 10px rgba(37, 99, 235, 0.45));
  }
}
</style>
