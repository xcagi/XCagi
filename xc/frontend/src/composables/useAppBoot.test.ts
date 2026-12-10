import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, inject, nextTick, ref, type Ref } from 'vue'
import { mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, disposePinia, type Pinia } from 'pinia'

const state = await vi.hoisted(async () => {
  const vue = await import('vue')
  return {
    route: vue.reactive({ name: 'chat', fullPath: '/', path: '/', meta: {} as Record<string, unknown>, query: {} }),
    authEpoch: vue.ref(0),
    accountEpoch: vue.ref(0),
    account: vue.reactive({
      workspaceReady: true, workspaceHydrationReady: true, sessionCheckUnavailable: false, loaded: true,
      localUserId: 41, isImpersonating: false,
      refreshFromServer: vi.fn(async () => undefined),
    }),
    mods: vue.reactive({ isLoaded: false, clientModsUiOff: false, loadError: null as string | null, initialize: vi.fn() }),
    ensureAuth: vi.fn(),
    router: { isReady: vi.fn(), replace: vi.fn(), push: vi.fn() },
    bridge: {
      installDesktopShellIntegrations: vi.fn(), installSwitchViewBridge: vi.fn(),
      installSandboxBridge: vi.fn(), bindLegacyUploadHooks: vi.fn(), uninstall: vi.fn(),
    },
    sync: { start: vi.fn(), stop: vi.fn() },
    runtime: { start: vi.fn(), stop: vi.fn() },
    actualRuntime: false, adminConsole: false, runtimeGet: vi.fn(), runtimePost: vi.fn(),
    stripModKeys: vi.fn(),
    loadFont: vi.fn(),
  }
})
vi.mock('vue-router', () => ({ useRoute: () => state.route, useRouter: () => state.router }))
vi.mock('@/stores/mods', () => ({ useModsStore: () => state.mods }))
vi.mock('@/stores/accountProfile', () => ({ useAccountProfileStore: () => state.account }))
vi.mock('@/stores/accountRuntime', async importOriginal => {
  const actual = await importOriginal<typeof import('@/stores/accountRuntime')>()
  return { useAccountRuntimeStore: () => state.actualRuntime ? actual.useAccountRuntimeStore() : state.runtime }
})
vi.mock('@/api/core', () => ({ api: { get: state.runtimeGet, post: state.runtimePost } }))
vi.mock('@/stores/workflowAiEmployees', () => ({ useWorkflowAiEmployeesStore: () => ({ stripModWorkflowEmployeeKeys: state.stripModKeys }) }))
vi.mock('@/utils/authSessionCache', () => ({
  getAuthSessionEpoch: () => state.authEpoch.value,
  captureAuthSession: () => {
    const auth = state.authEpoch.value, account = state.accountEpoch.value
    return () => auth === state.authEpoch.value && account === state.accountEpoch.value
  },
}))
vi.mock('@/utils/productReadAccountScope', () => ({ productReadAccountEpoch: state.accountEpoch }))
vi.mock('@/composables/useStartupAuth', () => ({ useStartupAuth: () => ({ ensureStartupAuthenticated: state.ensureAuth }) }))
vi.mock('@/composables/useAppShellBridge', () => ({ useAppShellBridge: () => state.bridge }))
vi.mock('@/composables/useXcmaxSync', () => ({ useXcmaxSync: () => state.sync }))
vi.mock('@/utils/adminConsoleUrl', () => ({ isAdminConsoleSpa: () => state.adminConsole }))
vi.mock('@/views/ImMessengerView.vue', () => ({ default: {} }))

import { useAppBoot } from './useAppBoot'
import { startupPageReadyKey, startupReadyKey } from './useStartupSplash'

function deferred<T = void>() {
  let resolve!: (value: T | PromiseLike<T>) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail })
  return { promise, resolve, reject }
}
async function settle() {
  for (let i = 0; i < 25; i++) { await Promise.resolve(); await nextTick() }
}
let wrapper: VueWrapper | undefined
let runtimePinia: Pinia | undefined
function mountBoot(viewPending?: Ref<boolean>) {
  let boot!: ReturnType<typeof useAppBoot>
  wrapper = mount(defineComponent({ setup() { boot = useAppBoot(viewPending); return () => h('div') } }), {
    global: { plugins: runtimePinia ? [runtimePinia] : [] },
  })
  return boot
}
function mountBootWithPage(prepare: (signal: AbortSignal) => Promise<void>) {
  let boot!: ReturnType<typeof useAppBoot>
  let registerPage!: (prepare: (signal: AbortSignal) => Promise<void>) => () => void
  let unregisterPage!: () => void
  const Page = defineComponent({ setup() {
    const register = inject(startupPageReadyKey)
    if (!register) throw new Error('missing startup page provider')
    registerPage = register
    unregisterPage = register(prepare)
    return () => h('section')
  } })
  wrapper = mount(defineComponent({ setup() { boot = useAppBoot(); return () => h(Page) } }))
  return { boot, registerPage, unregisterPage }
}
const originalFonts = Object.getOwnPropertyDescriptor(document, 'fonts')

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  state.route.name = 'chat'; state.route.path = '/'; state.route.fullPath = '/'; state.route.meta = {}
  state.authEpoch.value = 0; state.accountEpoch.value = 0
  state.account.workspaceReady = true; state.account.sessionCheckUnavailable = false
  state.account.workspaceHydrationReady = true
  state.account.localUserId = 41; state.account.isImpersonating = false
  state.actualRuntime = false
  state.adminConsole = false
  state.runtimeGet.mockReset().mockResolvedValue({
    success: true, managed_by: 'account', qualification: 'required',
    route: { model: 'saved-model', route_identity: 'saved-route' },
  })
  state.runtimePost.mockReset().mockResolvedValue({ success: true })
  state.account.refreshFromServer.mockReset().mockImplementation(async () => undefined)
  state.mods.isLoaded = false; state.mods.clientModsUiOff = false; state.mods.loadError = null
  state.ensureAuth.mockReset().mockResolvedValue({ ok: true, entitledModIds: ['owned-mod'], accountUsername: 'synthetic-user' })
  state.runtime.start.mockReset().mockResolvedValue(undefined)
  state.mods.initialize.mockReset().mockImplementation(async () => { state.mods.isLoaded = true })
  state.router.isReady.mockReset().mockResolvedValue(undefined)
  state.router.replace.mockReset().mockResolvedValue(undefined)
  state.loadFont.mockReset().mockResolvedValue([{ status: 'loaded' }])
  Object.defineProperty(document, 'fonts', { configurable: true, value: { load: state.loadFont } })
})
afterEach(() => {
  wrapper?.unmount(); wrapper = undefined
  if (runtimePinia) disposePinia(runtimePinia)
  runtimePinia = undefined
  vi.useRealTimers()
  if (originalFonts) Object.defineProperty(document, 'fonts', originalFonts)
  else Reflect.deleteProperty(document, 'fonts')
})

describe('workspace startup readiness', () => {
  it.each(['open', 'visibility', 'bfcache'])('automatically prepares a required route once without blocking workspace %s', async event => {
    state.actualRuntime = true
    runtimePinia = createPinia()
    const boot = mountBoot()
    await settle()
    expect(boot.appReady.value).toBe(true)
    expect(state.runtimePost).toHaveBeenCalledExactlyOnceWith('/api/desktop/agent-runtime/qualification', { retry: false }, expect.objectContaining({ retry: false }))
    if (event !== 'open') {
      state.runtimeGet.mockClear(); state.runtimePost.mockClear()
      if (event === 'visibility') {
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' })
        document.dispatchEvent(new Event('visibilitychange'))
      } else window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))
      await settle()
    }
    expect(state.runtimeGet).toHaveBeenCalledWith('/api/desktop/agent-runtime/qualification', {}, expect.objectContaining({ cache: 'no-store', retry: false }))
    expect(state.runtimePost).toHaveBeenCalledTimes(event === 'open' ? 1 : 0)
    expect(boot.appReady.value).toBe(true)
  })

  it('reads runtime status after authenticated hydration without blocking the usable workspace', async () => {
    const qualification = deferred()
    state.runtime.start.mockReturnValue(qualification.promise)
    state.account.workspaceHydrationReady = false
    const boot = mountBoot()
    await settle()
    expect(state.runtime.start).not.toHaveBeenCalled()
    state.account.workspaceHydrationReady = true
    await settle()
    expect(state.runtime.start).toHaveBeenCalledOnce()
    expect(boot.appReady.value).toBe(true)
    expect(boot.startupVisible.value).toBe(false)
    state.route.name = 'login'; state.route.meta = { hideChrome: true }
    await settle()
    expect(state.runtime.stop).toHaveBeenCalled()
    qualification.resolve()
  })

  it('keeps verified workspace data while waiting for the latest hydration', async () => {
    state.account.workspaceHydrationReady = false
    const boot = mountBoot()
    await settle()
    expect(state.account.workspaceReady).toBe(true)
    expect(boot.startupVisible.value).toBe(true)
    expect(boot.appReady.value).toBe(false)
    expect(state.mods.initialize).not.toHaveBeenCalled()
    state.account.workspaceHydrationReady = true
    await settle()
    expect(boot.appReady.value).toBe(true)
  })
  it('waits for authentication while keeping the view mounted underneath', async () => {
    const auth = deferred<{ ok: boolean; entitledModIds: string[] }>()
    state.ensureAuth.mockReturnValue(auth.promise)
    const boot = mountBoot()
    expect(wrapper!.exists()).toBe(true)
    await settle()
    expect(boot.appReady.value).toBe(false)
    expect(boot.startupVisible.value).toBe(true)
    expect(state.mods.initialize).not.toHaveBeenCalled()
    auth.resolve({ ok: true, entitledModIds: [] })
    await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it('retries a session check that timed out and enters once it succeeds', async () => {
    state.ensureAuth
      .mockResolvedValueOnce({ ok: false, entitledModIds: [], unavailable: true })
      .mockResolvedValueOnce({ ok: true, entitledModIds: [] })
    const boot = mountBoot()
    await settle()
    expect(boot.startupError.value).toBe('')
    await vi.advanceTimersByTimeAsync(500)
    await settle()
    expect(state.ensureAuth).toHaveBeenCalledTimes(2)
    expect(boot.startupError.value).toBe('')
    expect(boot.appReady.value).toBe(true)
  })

  it('keeps retrying an unreachable session without claiming readiness', async () => {
    state.ensureAuth.mockResolvedValue({ ok: false, entitledModIds: [], unavailable: true })
    const boot = mountBoot()
    await settle()
    await vi.advanceTimersByTimeAsync(2_000)
    await settle()
    expect(state.ensureAuth).toHaveBeenCalledTimes(3)
    expect(boot.appReady.value).toBe(false)
    expect(boot.startupError.value).toBe('')
    await boot.cancelStartup()
    expect(boot.startupError.value).toContain('工作台准备已取消')
  })

  it('still sends a signed-out session back to login without retrying', async () => {
    state.ensureAuth.mockResolvedValue({ ok: false, entitledModIds: [] })
    const boot = mountBoot()
    await settle()
    expect(state.ensureAuth).toHaveBeenCalledOnce()
    expect(boot.appReady.value).toBe(false)
    expect(boot.startupError.value).toContain('登录未确认')
  })

  it('waits for current workspace hydration within authenticated startup', async () => {
    const hydration = deferred()
    state.account.workspaceReady = false
    state.ensureAuth.mockImplementation(async () => {
      await hydration.promise
      state.account.workspaceReady = true
      return { ok: true, entitledModIds: [] }
    })
    const boot = mountBoot()
    await settle()
    expect(boot.appReady.value).toBe(false)
    hydration.resolve()
    await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it('waits for a superseding profile hydration after the auth helper has returned', async () => {
    state.account.workspaceReady = false
    const boot = mountBoot()
    await settle()
    expect(state.ensureAuth).toHaveBeenCalled()
    expect(state.mods.initialize).not.toHaveBeenCalled()
    expect(boot.startupError.value).toBe('')
    state.account.workspaceReady = true
    await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it.each(['ready', 'unavailable'] as const)('rechecks the latest workspace after page data finishes: %s', async outcome => {
    const page = deferred()
    const prepare = vi.fn(() => page.promise)
    const { boot } = mountBootWithPage(prepare)
    await settle()
    expect(prepare).toHaveBeenCalledOnce()
    state.account.workspaceHydrationReady = false
    page.resolve()
    await settle()
    expect(boot.appReady.value).toBe(false)
    expect(boot.startupVisible.value).toBe(true)
    expect(boot.startupError.value).toBe('')
    if (outcome === 'ready') state.account.workspaceHydrationReady = true
    else state.account.sessionCheckUnavailable = true
    await settle()
    if (outcome === 'unavailable') await vi.advanceTimersByTimeAsync(2_000)
    expect(boot.appReady.value).toBe(outcome === 'ready')
    if (outcome === 'unavailable') {
      expect(boot.startupError.value).toBe('')
      await boot.cancelStartup()
      expect(boot.startupError.value).toContain('工作台准备已取消')
    } else expect(boot.startupError.value).toBe('')
  })

  it('ignores a removed page rejection and waits for its newly registered replacement', async () => {
    const oldPage = deferred(), newPage = deferred()
    const prepareOld = vi.fn(() => oldPage.promise)
    const prepareNew = vi.fn(() => newPage.promise)
    const { boot, registerPage, unregisterPage } = mountBootWithPage(prepareOld)
    await settle()
    expect(prepareOld).toHaveBeenCalledOnce()
    unregisterPage()
    registerPage(prepareNew)
    oldPage.reject(new Error('retired page data failed'))
    await settle()
    expect(prepareNew).toHaveBeenCalledOnce()
    expect(boot.appReady.value).toBe(false)
    expect(boot.startupError.value).toBe('')
    newPage.resolve()
    await settle()
    expect(boot.appReady.value).toBe(true)
    expect(boot.startupVisible.value).toBe(false)
  })

  it('keeps an error from a still-registered page actionable', async () => {
    const page = deferred()
    const prepare = vi.fn(() => page.promise)
    const { boot } = mountBootWithPage(prepare)
    await settle()
    expect(prepare).toHaveBeenCalledOnce()
    page.reject(new Error('current page data failed'))
    await settle()
    expect(boot.appReady.value).toBe(false)
    expect(boot.startupVisible.value).toBe(true)
    expect(boot.startupError.value).toContain('current page data failed')
  })

  it('keeps waiting after swallowed session check failures', async () => {
    state.account.workspaceReady = false
    const boot = mountBoot()
    await settle()
    state.account.sessionCheckUnavailable = true
    await settle()
    await vi.advanceTimersByTimeAsync(2_000)
    expect(boot.appReady.value).toBe(false)
    expect(boot.startupError.value).toBe('')
    expect(state.mods.initialize).not.toHaveBeenCalled()
    await boot.cancelStartup()
    expect(boot.startupError.value).toContain('工作台准备已取消')
  })

  it('retries a session check and enters once the workspace hydrates', async () => {
    state.account.workspaceReady = false
    state.account.workspaceHydrationReady = false
    state.account.sessionCheckUnavailable = true
    state.account.refreshFromServer.mockImplementation(async () => {
      state.account.sessionCheckUnavailable = false
      state.account.workspaceReady = true
      state.account.workspaceHydrationReady = true
    })
    const boot = mountBoot()
    await settle()
    await vi.advanceTimersByTimeAsync(500)
    await settle()
    expect(state.account.refreshFromServer).toHaveBeenCalled()
    expect(boot.appReady.value).toBe(true)
    expect(boot.startupError.value).toBe('')
  })

  it('does not treat a stale session-check flag as a workspace failure when hydration is ready', async () => {
    state.account.sessionCheckUnavailable = true
    const boot = mountBoot()
    await settle()
    expect(boot.appReady.value).toBe(true)
    expect(boot.startupError.value).not.toContain('工作空间资料未就绪')
  })

  it('retires pending hydration on cancel and ignores its late readiness', async () => {
    state.account.workspaceReady = false
    const boot = mountBoot()
    await settle()
    await boot.cancelStartup()
    expect(boot.startupError.value).toBeTruthy()
    state.account.workspaceReady = true
    await settle()
    expect(state.mods.initialize).not.toHaveBeenCalled()
    expect(boot.appReady.value).toBe(false)
  })

  it('does not let a retired hydration signal skip the new account authentication or hydration', async () => {
    state.account.workspaceReady = false
    const auth = deferred<{ ok: boolean; entitledModIds: string[] }>()
    state.ensureAuth.mockResolvedValueOnce({ ok: true, entitledModIds: ['old-mod'] }).mockReturnValueOnce(auth.promise)
    const boot = mountBoot()
    await settle()
    state.authEpoch.value++
    await settle()
    state.account.workspaceReady = true
    await settle()
    expect(state.mods.initialize).not.toHaveBeenCalled()
    expect(boot.appReady.value).toBe(false)
    state.account.workspaceReady = false
    auth.resolve({ ok: true, entitledModIds: ['current-mod'] })
    await settle()
    expect(state.mods.initialize).not.toHaveBeenCalled()
    state.account.workspaceReady = true
    await settle()
    expect(state.mods.initialize).toHaveBeenCalledWith(true, expect.objectContaining({ entitledModIds: ['current-mod'] }))
    expect(boot.appReady.value).toBe(true)
  })

  it('waits for verified Mod initialization and preserves the auth entitlement contract', async () => {
    const mods = deferred()
    state.mods.initialize.mockImplementation(async () => { await mods.promise; state.mods.isLoaded = true })
    const boot = mountBoot()
    await settle()
    expect(boot.appReady.value).toBe(false)
    expect(state.mods.initialize).toHaveBeenCalledWith()
    mods.resolve()
    await settle()
    expect(state.mods.initialize).toHaveBeenCalledWith(true, expect.objectContaining({
      entitledModIds: ['owned-mod'], accountUsername: 'synthetic-user',
    }))
    expect(boot.appReady.value).toBe(true)
    expect(boot.startupVisible.value).toBe(false)
  })

  it('waits for the critical icon font after data is ready', async () => {
    const font = deferred<unknown[]>()
    state.loadFont.mockReturnValue(font.promise)
    const boot = mountBoot()
    await settle()
    expect(state.mods.isLoaded).toBe(true)
    expect(state.loadFont).toHaveBeenCalled()
    expect(boot.appReady.value).toBe(false)
    font.resolve([{ status: 'loaded' }])
    await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it('keeps a resolved data and font startup protected until the current view resolves', async () => {
    const pending = ref(true)
    const boot = mountBoot(pending)
    await settle()
    expect(state.loadFont).toHaveBeenCalled()
    expect(boot.appReady.value).toBe(false)
    expect(boot.startupVisible.value).toBe(true)
    pending.value = false
    await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it('keeps startup pending until its view resolves', async () => {
    const pending = ref(true)
    const boot = mountBoot(pending)
    await settle()
    pending.value = false
    await settle()
    expect(boot.appReady.value).toBe(true)
    expect(boot.startupError.value).toBe('')
  })

  it('retires the pending-view listener on cancel and waits again on retry', async () => {
    const removeListener = vi.spyOn(AbortSignal.prototype, 'removeEventListener')
    const pending = ref(true)
    const boot = mountBoot(pending)
    try {
      await settle()
      boot.cancelStartup()
      await settle()
      expect(removeListener).toHaveBeenCalledWith('abort', expect.any(Function))
      pending.value = false
      await settle()
      expect(boot.appReady.value).toBe(false)
      pending.value = true
      boot.retryStartup()
      await settle()
      expect(boot.appReady.value).toBe(false)
      pending.value = false
      await settle()
      expect(boot.appReady.value).toBe(true)
    } finally { removeListener.mockRestore() }
  })

  it.each(['workspace', 'session', 'mods'] as const)('does not treat a swallowed %s failure as readiness', async (failure) => {
    if (failure === 'workspace') state.account.workspaceReady = false
    if (failure === 'session') {
      state.account.workspaceHydrationReady = false
      state.account.sessionCheckUnavailable = true
    }
    if (failure === 'mods') state.mods.initialize.mockResolvedValue(undefined)
    const boot = mountBoot()
    await settle()
    if (failure === 'workspace') {
      expect(boot.startupError.value).toBe('')
    }
    if (failure === 'session') await vi.advanceTimersByTimeAsync(2_000)
    expect(boot.appReady.value).toBe(false)
    expect(boot.startupVisible.value).toBe(true)
    if (failure === 'mods') expect(boot.startupError.value).toBeTruthy()
    else expect(boot.startupError.value).toBe('')
    await boot.cancelStartup()
    expect(boot.startupError.value).toContain('工作台准备已取消')
  })

  it('shows an initialization error and retries the required work', async () => {
    state.mods.initialize.mockRejectedValueOnce(new Error('synthetic backend failure'))
    const boot = mountBoot()
    await settle()
    expect(boot.startupError.value).toContain('synthetic backend failure')
    expect(boot.appReady.value).toBe(false)
    boot.retryStartup()
    await settle()
    expect(boot.startupError.value).toBe('')
    expect(boot.appReady.value).toBe(true)
  })

  it('waits for the critical font instead of timing out startup', async () => {
    const font = deferred<unknown[]>()
    state.loadFont.mockReturnValue(font.promise)
    const boot = mountBoot()
    await settle()
    await vi.advanceTimersByTimeAsync(30_000)
    expect(boot.startupError.value).toBe('')
    expect(boot.appReady.value).toBe(false)
    font.resolve([{ status: 'loaded' }])
    await settle()
    expect(boot.startupError.value).toBe('')
    expect(boot.appReady.value).toBe(true)
  })

  it('only releases the newest of consecutive retries', async () => {
    const first = deferred<unknown[]>(), second = deferred<unknown[]>(), latest = deferred<unknown[]>()
    state.loadFont.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise).mockReturnValueOnce(latest.promise)
    const boot = mountBoot()
    await settle()
    boot.retryStartup(); await settle()
    boot.retryStartup(); await settle()
    first.resolve([{ status: 'loaded' }]); second.resolve([{ status: 'loaded' }]); await settle()
    expect(boot.appReady.value).toBe(false)
    latest.resolve([{ status: 'loaded' }]); await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it('keeps the workbench up when only the scope generation changes', async () => {
    const boot = mountBoot()
    await settle()
    expect(boot.appReady.value).toBe(true)
    const calls = state.ensureAuth.mock.calls.length
    state.accountEpoch.value++
    state.route.fullPath = '/chat?hydrating=1'
    await settle()
    expect(state.ensureAuth.mock.calls.length).toBe(calls)
    expect(boot.appReady.value).toBe(true)
    expect(boot.startupVisible.value).toBe(false)
    expect(state.router.replace).not.toHaveBeenCalled()
  })

  it.each(['auth'] as const)('retires old %s scope work and waits for the new session', async (scope) => {
    const old = deferred<unknown[]>(), current = deferred<unknown[]>()
    state.loadFont.mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise)
    const boot = mountBoot()
    await settle()
    if (scope === 'auth') state.authEpoch.value++
    expect(boot.appReady.value).toBe(false)
    await settle()
    old.resolve([{ status: 'loaded' }]); await settle()
    expect(boot.appReady.value).toBe(false)
    current.resolve([{ status: 'loaded' }]); await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it('does not use an old authenticated result after an account switch', async () => {
    const old = deferred<{ ok: boolean; entitledModIds: string[] }>()
    const current = deferred<{ ok: boolean; entitledModIds: string[] }>()
    state.ensureAuth.mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise)
    const boot = mountBoot()
    await settle()
    state.authEpoch.value++
    await settle()
    old.resolve({ ok: true, entitledModIds: ['old-mod'] })
    await settle()
    expect(state.mods.initialize).not.toHaveBeenCalled()
    expect(boot.appReady.value).toBe(false)
    current.resolve({ ok: true, entitledModIds: ['current-mod'] })
    await settle()
    expect(state.mods.initialize).toHaveBeenCalledWith(true, expect.objectContaining({ entitledModIds: ['current-mod'] }))
    expect(boot.appReady.value).toBe(true)
  })

  it('drains a previous account Mod request before accepting the new account result', async () => {
    const old = deferred(), current = deferred()
    let forced = 0
    state.mods.initialize.mockImplementation(async (force?: boolean) => {
      if (force) {
        forced++
        await (forced === 1 ? old.promise : current.promise)
      } else if (forced === 1) await old.promise
      state.mods.isLoaded = true
    })
    const boot = mountBoot()
    await settle()
    state.authEpoch.value++
    await settle()
    old.resolve(); await settle()
    expect(forced).toBe(2)
    expect(boot.appReady.value).toBe(false)
    current.resolve(); await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it('honors publicAccess metadata even with normal chrome', async () => {
    state.route.name = 'public-preview'; state.route.meta = { publicAccess: true }
    const boot = mountBoot()
    await settle()
    expect(boot.appReady.value).toBe(true)
    expect(state.ensureAuth).not.toHaveBeenCalled()
  })

  it.each(['login', 'lan-gate', 'product-onboarding'])('allows the public %s route without protected startup', async (name) => {
    state.route.name = name; state.route.meta = { hideChrome: true, publicAccess: true }
    const boot = mountBoot()
    await settle()
    expect(boot.appReady.value).toBe(true)
    expect(boot.startupVisible.value).toBe(false)
    expect(state.ensureAuth).not.toHaveBeenCalled()
    expect(state.mods.initialize).not.toHaveBeenCalled()
  })

  it('retires pending work on login and starts a fresh gate on return', async () => {
    const old = deferred<unknown[]>(), current = deferred<unknown[]>()
    state.loadFont.mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise)
    const boot = mountBoot()
    await settle()
    state.route.name = 'login'; state.route.meta = { hideChrome: true }
    await settle()
    expect(boot.startupVisible.value).toBe(false)
    state.route.meta = {}; state.route.name = 'chat'
    await settle()
    old.resolve([{ status: 'loaded' }]); await settle()
    expect(boot.appReady.value).toBe(false)
    current.resolve([{ status: 'loaded' }]); await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it('cancels protected startup without a late successful release', async () => {
    const font = deferred<unknown[]>()
    state.loadFont.mockReturnValue(font.promise)
    const boot = mountBoot()
    await settle()
    boot.cancelStartup()
    await settle()
    expect(state.router.replace).toHaveBeenCalled()
    font.resolve([{ status: 'loaded' }]); await settle()
    expect(boot.appReady.value).toBe(false)
  })

  it('installs shell integrations once and cleans up when unmounted', async () => {
    const font = deferred<unknown[]>()
    state.loadFont.mockReturnValue(font.promise)
    const boot = mountBoot()
    await settle()
    expect(state.bridge.installDesktopShellIntegrations).toHaveBeenCalledOnce()
    expect(state.bridge.installSwitchViewBridge).toHaveBeenCalledOnce()
    wrapper!.unmount(); wrapper = undefined
    font.resolve([{ status: 'loaded' }]); await settle()
    expect(boot.appReady.value).toBe(false)
    expect(state.bridge.uninstall).toHaveBeenCalledOnce()
    expect(state.sync.stop).toHaveBeenCalled()
  })

  it('does not restart startup when the route changes under the splash', async () => {
    const font = deferred<unknown[]>()
    state.loadFont.mockReturnValue(font.promise)
    const boot = mountBoot()
    await settle()
    expect(boot.startupVisible.value).toBe(true)
    const before = state.loadFont.mock.calls.length
    state.route.fullPath = '/settings'
    await settle()
    expect(state.loadFont.mock.calls.length).toBe(before)
    font.resolve([{ status: 'loaded' }]); await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it('re-initializes mods when the tab becomes visible after a ready workspace lost its catalog', async () => {
    const boot = mountBoot()
    await settle()
    expect(boot.appReady.value).toBe(true)
    state.mods.isLoaded = false
    state.mods.initialize.mockClear()
    state.runtime.start.mockClear()
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' })
    document.dispatchEvent(new Event('visibilitychange'))
    await settle()
    expect(state.mods.initialize).toHaveBeenCalled()
    expect(state.runtime.start).toHaveBeenCalledOnce()
  })

  it('retries startup from a persisted pageshow after bfcache restore', async () => {
    const font = deferred<unknown[]>()
    state.loadFont.mockReturnValue(font.promise)
    const boot = mountBoot()
    await settle()
    expect(boot.startupVisible.value).toBe(true)
    const before = state.loadFont.mock.calls.length
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))
    await settle()
    expect(state.loadFont.mock.calls.length).toBeGreaterThan(before)
    font.resolve([{ status: 'loaded' }]); await settle()
  })
})


it('provides authoritative readiness before a DOM mirror exists and synchronously retires it on account restart', async () => {
  let boot!: ReturnType<typeof useAppBoot>
  let ready!: Readonly<Ref<boolean>>
  const Page = defineComponent({ setup() {
    ready = inject(startupReadyKey)!
    expect(ready.value).toBe(false)
    return () => h('section')
  } })
  wrapper = mount(defineComponent({ setup() { boot = useAppBoot(); return () => h(Page) } }))
  await settle()
  expect(ready.value).toBe(true)
  expect(boot.appReady.value).toBe(true)
  state.ensureAuth.mockReturnValue(new Promise(() => {}))
  state.authEpoch.value++
  // No nextTick: consumers cannot observe the previous account as ready.
  expect(ready.value).toBe(false)
  expect(boot.appReady.value).toBe(false)
})

describe('admin login transition recovery', () => {
  function enterAdminFromLogin() {
    state.adminConsole = true
    state.route.name = 'login'
    state.route.path = '/login'
    state.route.fullPath = '/login'
    state.route.meta = { hideChrome: true, publicAccess: true }
    const boot = mountBoot()
    state.route.name = 'xcmax-admin'
    state.route.path = '/xcmax-admin'
    state.route.fullPath = '/xcmax-admin'
    state.route.meta = { hostAdmin: true, requiresAdminAccount: true }
    return boot
  }

  it('does not restart authenticated admin startup on protected menu navigation or back', async () => {
    const boot = enterAdminFromLogin()
    await settle()
    expect(boot.appReady.value).toBe(true)
    const authCalls = state.ensureAuth.mock.calls.length
    const modCalls = state.mods.initialize.mock.calls.length
    state.ensureAuth.mockReturnValue(new Promise(() => {}))
    for (const [name, path] of [
      ['market-overview', '/market-overview'],
      ['delivery-center', '/delivery-center'],
      ['chat', '/'],
    ]) {
      state.route.name = name
      state.route.path = path
      state.route.fullPath = path
      state.route.meta = { title: name, requiresAdminAccount: true, hostAdmin: true }
      await settle()
      expect(boot.appReady.value).toBe(true)
      expect(boot.startupVisible.value).toBe(false)
    }
    expect(state.ensureAuth).toHaveBeenCalledTimes(authCalls)
    expect(state.mods.initialize).toHaveBeenCalledTimes(modCalls)
    state.authEpoch.value++
    expect(boot.appReady.value).toBe(false)
    expect(boot.startupVisible.value).toBe(true)
  })

  it('admits only an authenticated hydrated admin shell even when optional catalog and page assets never finish', async () => {
    state.mods.initialize.mockReturnValue(new Promise(() => {}))
    state.loadFont.mockReturnValue(new Promise(() => {}))
    state.account.workspaceHydrationReady = false
    const boot = enterAdminFromLogin()
    await settle()
    expect(boot.startupVisible.value).toBe(true)
    expect(state.mods.initialize).not.toHaveBeenCalled()
    state.account.workspaceHydrationReady = true
    await settle()
    expect(state.mods.initialize).toHaveBeenCalled()
    expect(boot.appReady.value).toBe(true)
    expect(boot.startupVisible.value).toBe(false)
    await vi.advanceTimersByTimeAsync(45_000)
    expect(boot.startupError.value).toBe('')
  })

  it('bounds a hung auth read, keeps protection, and permits a fresh login transition', async () => {
    const old = deferred<{ ok: boolean; entitledModIds: string[] }>()
    state.ensureAuth.mockReturnValueOnce(old.promise)
    const boot = enterAdminFromLogin()
    await settle()
    expect(boot.startupStage.value).toContain('正在确认登录')
    expect(boot.appReady.value).toBe(false)
    await vi.advanceTimersByTimeAsync(45_000)
    expect(boot.startupError.value).toContain('工作台准备超时')
    expect(boot.startupVisible.value).toBe(true)
    expect(boot.appReady.value).toBe(false)
    expect(state.mods.initialize).not.toHaveBeenCalled()
    expect(state.router.replace).not.toHaveBeenCalled()
    boot.retryStartup()
    await settle()
    expect(boot.appReady.value).toBe(true)
    const calls = state.mods.initialize.mock.calls.length
    old.resolve({ ok: true, entitledModIds: ['retired-mod'] })
    await settle()
    await vi.advanceTimersByTimeAsync(45_000)
    expect(state.mods.initialize).toHaveBeenCalledTimes(calls)
    expect(boot.startupError.value).toBe('')
    expect(boot.appReady.value).toBe(true)
  })

  it('rechecks a silently stalled workspace instead of waiting indefinitely', async () => {
    state.account.workspaceReady = false
    state.account.workspaceHydrationReady = false
    state.account.refreshFromServer.mockImplementationOnce(async () => {
      state.account.workspaceReady = true
      state.account.workspaceHydrationReady = true
    })
    const boot = enterAdminFromLogin()
    await settle()
    expect(boot.appReady.value).toBe(false)
    expect(state.mods.initialize).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(5_000)
    await settle()
    expect(state.account.refreshFromServer).toHaveBeenCalledOnce()
    expect(boot.appReady.value).toBe(true)
    expect(boot.startupError.value).toBe('')
  })

  it('keeps a never-ready workspace protected and exposes retry after the deadline', async () => {
    state.account.workspaceHydrationReady = false
    const boot = enterAdminFromLogin()
    await settle()
    await vi.advanceTimersByTimeAsync(45_000)
    expect(state.account.refreshFromServer).toHaveBeenCalledOnce()
    expect(boot.startupError.value).toContain('正在确认工作空间')
    expect(boot.appReady.value).toBe(false)
    expect(state.mods.initialize).not.toHaveBeenCalled()
    state.account.workspaceHydrationReady = true
    await settle()
    expect(boot.appReady.value).toBe(false)
    boot.retryStartup()
    await settle()
    expect(boot.appReady.value).toBe(true)
  })

  it('bounds repeated temporary auth outages without redirecting as logout', async () => {
    state.ensureAuth.mockResolvedValue({ ok: false, entitledModIds: [], unavailable: true })
    const boot = enterAdminFromLogin()
    await settle()
    await vi.advanceTimersByTimeAsync(45_000)
    expect(state.ensureAuth.mock.calls.length).toBeGreaterThan(1)
    expect(boot.startupError.value).toContain('工作台准备超时')
    expect(boot.appReady.value).toBe(false)
    expect(state.router.replace).not.toHaveBeenCalled()
  })
})
