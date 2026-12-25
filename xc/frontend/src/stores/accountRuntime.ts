import { onScopeDispose, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { api } from '@/api/core'
import { PLATFORM_MODEL_CHANGED_EVENT, PLATFORM_MODEL_CHANGED_KEY } from '@/api/platformModel'
import { captureAuthSession, getAuthSessionEpoch } from '@/utils/authSessionCache'
import { productReadAccountEpoch } from '@/utils/productReadAccountScope'
import { useAccountProfileStore } from './accountProfile'

type ModelStatus = { managed_by: 'account' | 'deployment'; route?: { model: string } }

export const useAccountRuntimeStore = defineStore('accountRuntime', () => {
  const account = useAccountProfileStore()
  const status = ref<ModelStatus | null>(null)
  const loading = ref(false)
  let request: AbortController | undefined
  function reset() {
    request?.abort()
    request = undefined
    status.value = null
    loading.value = false
  }
  async function refresh() {
    reset()
    if (account.localUserId == null || account.isImpersonating) return
    const controller = request = new AbortController()
    const current = captureAuthSession()
    loading.value = true
    try {
      const result = await api.get<ModelStatus>('/api/desktop/agent-runtime/model', {}, {
        signal: controller.signal, cache: 'no-store', retry: false,
      })
      if (request === controller && current()) status.value = result
    } catch {
      if (request === controller) status.value = null
    } finally {
      if (request === controller) loading.value = false
    }
  }
  const changed = () => { void refresh() }
  const storage = (event: StorageEvent) => { if (event.key === PLATFORM_MODEL_CHANGED_KEY) changed() }
  watch(() => [getAuthSessionEpoch(), productReadAccountEpoch.value, account.localUserId, account.isImpersonating], reset, { flush: 'sync' })
  window.addEventListener(PLATFORM_MODEL_CHANGED_EVENT, changed)
  window.addEventListener('storage', storage)
  onScopeDispose(() => {
    reset()
    window.removeEventListener(PLATFORM_MODEL_CHANGED_EVENT, changed)
    window.removeEventListener('storage', storage)
  })
  return { status, loading, refresh }
})
