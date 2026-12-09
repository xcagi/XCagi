<template>
  <div v-if="reviewing || hasQuestion" class="corp-handoff" @keydown.esc="close">
    <button v-if="!reviewing" type="button" class="corp-handoff-link" @click="open">带着需求找小X <span aria-hidden="true">→</span></button>
    <form v-else @submit.prevent="confirm">
      <label for="corp-handoff-draft">要带给小X的需求</label>
      <textarea id="corp-handoff-draft" ref="input" v-model="draft" :maxlength="MAX_ADVISOR_DRAFT"
        rows="2" placeholder="例如，我们做电商，希望减少订单重复录入。" />
      <p>我把你刚才说的情况整理在这里，你可以核对或补充，不用再从头讲一遍。确认后只填入小X的对话框，由你决定是否发送，不会自动提交工单。</p>
      <p v-if="draft.trim().length > MAX_ADVISOR_DRAFT" role="alert">完整需求已保留，请精简到 {{ MAX_ADVISOR_DRAFT }} 字以内再确认，不会自动截断。</p>
      <p v-else-if="storageError" role="alert">浏览器暂时无法保存需求。您可以复制上面的文字，再直接进入咨询。</p>
      <div class="corp-handoff-actions">
        <button type="submit" :disabled="!draft.trim() || draft.trim().length > MAX_ADVISOR_DRAFT">确认并交给小X</button>
        <a :href="advisorUrl" @click="discard">直接进入咨询</a>
        <button type="button" @click="close">取消</button>
      </div>
    </form>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useAgentStore } from '../../stores/agent'
import { CORP_LINKS } from '../../content/siteKnowledge'
import { MAX_ADVISOR_DRAFT, saveCorpAdvisorDraft, suggestCorpAdvisorDraft } from '../../corp-butler/corpReceptionSession'

const advisorUrl = CORP_LINKS.solutions + '#online-consultation'
const store = useAgentStore()
const publicSite = Boolean(document.getElementById('xc-corp-butler-root'))
const hasQuestion = computed(() => publicSite && store.messages.some(m => m.role === 'user'))
const draft = ref('')
const reviewing = ref(false)
const storageError = ref(false)
const input = ref<HTMLTextAreaElement | null>(null)

async function open() {
  if (!publicSite) {
    window.location.assign(advisorUrl)
    return
  }
  draft.value = suggestCorpAdvisorDraft(store.messages)
  reviewing.value = true
  storageError.value = false
  await nextTick()
  input.value?.focus()
}

function close() {
  reviewing.value = false
  draft.value = ''
  storageError.value = false
}

store.$onAction(({ name }) => { if (name === 'clearMessages') close() })

function discard() {
  saveCorpAdvisorDraft('')
  close()
}

function confirm() {
  if (!draft.value.trim()) return
  if (!saveCorpAdvisorDraft(draft.value)) {
    storageError.value = true
    return
  }
  window.location.assign(advisorUrl)
}

defineExpose({ open })
</script>

<style scoped>
.corp-handoff { padding: 0 14px 6px; color: #242937; font-size: 13px; }
.corp-handoff-link, .corp-handoff-actions a, .corp-handoff-actions button { color: #354a78; font: inherit; }
.corp-handoff-link, .corp-handoff-actions button { background: transparent; border: 0; cursor: pointer; padding: 5px 0; }
.corp-handoff form { border-top: 1px solid #d8deea; padding-top: 8px; }
.corp-handoff label { display: block; font-weight: 600; }
.corp-handoff textarea { box-sizing: border-box; width: 100%; margin-top: 5px; padding: 6px 8px; resize: vertical;
  color: #242937; background: #fff; border: 1px solid #a7b2c4; border-radius: 6px; font: inherit; }
.corp-handoff p { margin: 4px 0; font-size: 12px; color: #505968; }
.corp-handoff-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
.corp-handoff-actions :disabled { opacity: .55; cursor: default; }
</style>
