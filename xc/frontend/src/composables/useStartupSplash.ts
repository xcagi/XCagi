import { getCurrentInstance, inject, onActivated, onBeforeUnmount, onDeactivated, ref, type InjectionKey, type Ref } from 'vue'
import { captureAuthSession } from '@/utils/authSessionCache'
import { routeChunkErrorPath } from '@/utils/routeLoadState'

export const startupReadyKey: InjectionKey<Readonly<Ref<boolean>>> = Symbol('startup-ready')

type PreparePage = (signal: AbortSignal) => Promise<void>
export const startupPageReadyKey: InjectionKey<(prepare: PreparePage) => () => void> = Symbol('startup-page-ready')

/** The mounted page owns its necessary data; the shell awaits the same read and retries it explicitly. */
export function useStartupPageReady(load: (current: () => boolean) => Promise<void>, scopeKey: () => unknown = () => undefined) {
  let version = 0, disposed = false, active = true, claimed = false
  let pending: Promise<void> | undefined
  let ownerCurrent = () => false
  function begin() {
    const request = ++version, sessionCurrent = captureAuthSession(), key = scopeKey()
    const current = () => !disposed && active && request === version && sessionCurrent() && Object.is(key, scopeKey())
    ownerCurrent = current
    pending = Promise.resolve().then(async () => {
      if (!current()) throw new Error('当前页面已改变，请重试')
      await load(current)
      if (!current()) throw new Error('当前页面已改变，请重试')
    })
    // The page also runs during ordinary navigation, outside a startup attempt.
    void pending.catch(() => {})
    return pending
  }
  const inSetup = !!getCurrentInstance()
  const register = inSetup ? inject(startupPageReadyKey, null) : null
  const prepare: PreparePage = async signal => {
    if (!pending || claimed || !ownerCurrent()) begin()
    claimed = true
    const request = version
    const retire = () => { if (request === version) version++ }
    signal.addEventListener('abort', retire, { once: true })
    if (signal.aborted) retire()
    try { await pending } finally { signal.removeEventListener('abort', retire) }
  }
  let unregister = register?.(prepare)
  if (inSetup) {
    onActivated(() => { active = true; unregister ??= register?.(prepare) })
    onDeactivated(() => { active = false; version++; unregister?.(); unregister = undefined })
    onBeforeUnmount(() => { disposed = true; version++; unregister?.() })
  }
  return () => { claimed = false; return begin() }
}

/** Only the local icon face is critical; unrelated fonts and business assets stay in the background. */
export async function waitForCriticalFonts(): Promise<void> {
  if (!document.fonts?.load) return
  const faces = await document.fonts.load('14px FontAwesome', '\uf015')
  if (!faces.length || faces.some(face => face.status !== 'loaded')) {
    throw new Error('工作台图标未加载完成，请重试或重新加载')
  }
}

/** Only completion admits the workspace; cancellation or a caller deadline retires the attempt. */
export function useStartupSplash() {
  const startupVisible = ref(true)
  const appReady = ref(false)
  const startupError = ref('')
  const startupStage = ref('正在准备工作台…')
  let generation = 0
  let disposed = false
  let attempt: AbortController | undefined

  function retire() {
    generation++
    attempt?.abort()
    attempt = undefined
  }

  async function runStartup(
    task: (current: () => boolean, stage: (text: string) => void, signal: AbortSignal) => Promise<void>,
    timeoutMs?: number,
  ) {
    retire()
    const controller = new AbortController()
    attempt = controller
    const request = generation
    const current = () => !disposed && request === generation
    if (routeChunkErrorPath.value) {
      startupVisible.value = false
      return
    }
    startupVisible.value = true
    appReady.value = false
    startupError.value = ''
    startupStage.value = '正在准备工作台…'
    let timer: ReturnType<typeof setTimeout> | undefined
    let onAbort: (() => void) | undefined
    const stage = (text: string) => { if (current()) startupStage.value = text }
    try {
      if (timeoutMs !== undefined) {
        // Race the entire attempt, not just its retry delay: even a hung read must
        // expose the existing recovery controls without admitting protected content.
        const deadline = new Promise<void>((resolve, reject) => {
          onAbort = () => resolve()
          controller.signal.addEventListener('abort', onAbort, { once: true })
          timer = setTimeout(() => reject(new Error(
            `工作台准备超时（${startupStage.value}），请重试或重新加载`,
          )), timeoutMs)
        })
        await Promise.race([deadline, task(current, stage, controller.signal)])
      } else {
        await task(current, stage, controller.signal)
      }
      if (!current()) return
      // Keep this successful session current for optional background handoff.
      // The next attempt, account change, cancellation or teardown retires it.
      startupVisible.value = false
      appReady.value = true
    } catch (error) {
      if (!current()) return
      retire()
      startupError.value = error instanceof Error ? error.message : '工作台准备失败，请重试'
    } finally {
      if (timer !== undefined) clearTimeout(timer)
      if (onAbort) controller.signal.removeEventListener('abort', onAbort)
    }
  }

  function cancelStartup() {
    retire()
    startupError.value = '工作台准备已取消，可重试或返回登录'
  }

  function dismissStartupSplashImmediate() {
    retire()
    startupVisible.value = false
    appReady.value = true
    startupError.value = ''
  }

  function teardownOnUnmount() { disposed = true; retire() }

  return { startupVisible, appReady, startupError, startupStage, runStartup,
    cancelStartup, dismissStartupSplashImmediate, teardownOnUnmount }
}
