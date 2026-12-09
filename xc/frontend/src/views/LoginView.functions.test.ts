/**
 * LoginView.vue 函数补全测试
 * 覆盖剩余未测函数：selectAdminLogin、startOidcLogin、
 * pollQrStatus（expired/confirmed 分支）、tryAutoLogin、applySavedLoginPreferences、
 * stopQrPoll、switchLoginMode('qr')、peelNestedLoginRedirect 边界
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'

// ── 外部依赖 mock ─────────────────────────────────────────

const mockAuthApiLogin = vi.fn()
const mockAuthApiOfflineLogin = vi.fn()
const mockAuthApiGetOidcStatus = vi.fn()
const mockAuthApiIssueAuthQr = vi.fn()
const mockAuthApiPollAuthQr = vi.fn()

vi.mock('@/api/auth', () => ({
  authApi: {
    login: (...args: unknown[]) => mockAuthApiLogin(...args),
    offlineLogin: (...args: unknown[]) => mockAuthApiOfflineLogin(...args),
    getOidcStatus: (...args: unknown[]) => mockAuthApiGetOidcStatus(...args),
    issueAuthQr: (...args: unknown[]) => mockAuthApiIssueAuthQr(...args),
    pollAuthQr: (...args: unknown[]) => mockAuthApiPollAuthQr(...args),
  },
  ApiError: class ApiError extends Error {
    data?: unknown
    constructor(message: string, data?: unknown) {
      super(message)
      this.data = data
    }
  },
}))

vi.mock('@/api/marketAccount', () => ({
  applyMarketTokensAfterFhdLogin: vi.fn(async () => {}),
}))

vi.mock('@/api', () => ({
  ApiError: class ApiError extends Error {
    data?: unknown
    constructor(message: string, data?: unknown) {
      super(message)
      this.data = data
    }
  },
}))

vi.mock('@/constants/loginBranding', () => ({
  loginAccountInputPlaceholder: () => '请输入账号',
  loginPageTitle: () => 'XCAGI 登录',
  loginPasswordInputPlaceholder: () => '请输入密码',
  marketRegisterUrl: () => 'https://xiu-ci.com/market/register?source=xcagi-desktop',
}))

const mockFetchProductSku = vi.fn(async () => 'generic')

vi.mock('@/utils/productSku', () => ({
  fetchProductSku: () => mockFetchProductSku(),
  isEnterpriseEdition: () => false,
}))

vi.mock('@/stores/accountProfile', () => ({
  useAccountProfileStore: () => ({
    applyFromLoginPayload: vi.fn(),
    refreshFromServer: vi.fn(),
    isAdminAccount: false,
    accountKind: 'personal',
    loaded: true,
  }),
}))

const mockIsAdminConsoleSpa = vi.fn(() => false)
const mockResolveAdminConsoleLoginUrl = vi.fn((redirect: string) => `/admin/login?redirect=${redirect}`)

vi.mock('@/utils/adminConsoleUrl', () => ({
  isAdminConsoleSpa: () => mockIsAdminConsoleSpa(),
  resolveAdminConsoleLoginUrl: (redirect: string) => mockResolveAdminConsoleLoginUrl(redirect),
}))

vi.mock('@/constants/adminOperatorNav', () => ({
  ADMIN_OPERATOR_HOME_ROUTE: 'admin-home',
}))

const mockLoadLoginPreferences = vi.fn(() => ({
  rememberPassword: false,
  autoLogin: false,
  username: '',
  password: '',
}))
const mockSaveLoginPreferences = vi.fn()

vi.mock('@/utils/loginPreferences', () => ({
  loadLoginPreferences: () => mockLoadLoginPreferences(),
  saveLoginPreferences: (...args: unknown[]) => mockSaveLoginPreferences(...args),
}))

vi.mock('@/utils/hostPackOnboardingGate', () => ({
  clearHostPackSkippedSession: vi.fn(),
}))

const mockHasRecentEnterpriseSessionHint = vi.fn(() => false)
const mockConsumeDesktopSessionBootstrapHint = vi.fn(async () => false)
const mockCanResumeRecentDesktopSession = vi.fn(async (isDesktop: boolean, isEnterprise: boolean, query: Record<string, unknown>) => {
  const error = query.error
  if (!isDesktop || !isEnterprise || query.oidc || query.oidc_error || (typeof error === 'string' && error.trim())) return false
  return mockHasRecentEnterpriseSessionHint() || (await mockConsumeDesktopSessionBootstrapHint())
})

vi.mock('@/utils/authSessionCache', () => ({
  canResumeRecentDesktopSession: (...args: [boolean, boolean, Record<string, unknown>]) => mockCanResumeRecentDesktopSession(...args),
  rememberEnterpriseSessionValid: () => undefined,
}))

const mockIsDesktopShell = vi.fn(() => false)

vi.mock('@/utils/desktopShell', () => ({
  isDesktopShell: () => mockIsDesktopShell(),
}))

vi.mock('@/stores/mods', () => ({
  useModsStore: () => ({
    initialize: vi.fn(async () => {}),
  }),
  readEntitledModIdsFromAuthPayload: () => [],
}))

vi.mock('qrcode', () => ({
  default: {
    toDataURL: vi.fn(async () => 'data:image/png;base64,fakeqr'),
  },
}))

vi.mock('@/components/OtpCells.vue', () => ({
  default: { template: '<div class="otp-cells-stub" />' },
}))

// ── helpers ────────────────────────────────────────────────

function resetLoginMocks(oidcEnabled = false) {
  vi.clearAllMocks()
  mockFetchProductSku.mockResolvedValue('generic')
  mockIsDesktopShell.mockReturnValue(false)
  mockHasRecentEnterpriseSessionHint.mockReturnValue(false)
  mockConsumeDesktopSessionBootstrapHint.mockResolvedValue(false)
  mockAuthApiGetOidcStatus.mockResolvedValue({ data: { enabled: oidcEnabled } })
  mockLoadLoginPreferences.mockReturnValue({ rememberPassword: false, autoLogin: false, username: '', password: '' })
  mockIsAdminConsoleSpa.mockReturnValue(false)
}

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', name: 'login', component: { template: '<div />' } },
      { path: '/', name: 'chat', component: { template: '<div />' } },
      { path: '/settings', name: 'settings', component: { template: '<div />' } },
      {
        path: '/login-register',
        name: 'login-register',
        component: { template: '<div />' },
      },
      {
        path: '/login-forgot-account',
        name: 'login-forgot-account',
        component: { template: '<div />' },
      },
      {
        path: '/login-forgot-password',
        name: 'login-forgot-password',
        component: { template: '<div />' },
      },
      {
        path: '/login-help',
        name: 'login-help',
        component: { template: '<div />' },
      },
    ],
  })
}

async function mountLoginView(query: Record<string, string> = {}) {
  const router = makeRouter()
  await router.push({ path: '/login', query })
  await router.isReady()

  const pinia = createPinia()
  setActivePinia(pinia)

  const wrapper = mount((await import('./LoginView.vue')).default, {
    global: {
      plugins: [router, pinia],
      stubs: {
        RouterLink: { template: '<a><slot /></a>' },
        RouterView: { template: '<div />' },
        OtpCells: { template: '<div class="otp-cells-stub" />' },
      },
    },
  })
  return { wrapper, router }
}

// ── test suites ────────────────────────────────────────────

describe('LoginView functions – selectAdminLogin', () => {
  beforeEach(() => {
    resetLoginMocks()
  })

  it('passes the visible one-use invitation code with a market password login', async () => {
    mockAuthApiLogin.mockResolvedValue({ success: false, message: 'invitation rejected' })
    const { wrapper } = await mountLoginView()
    await wrapper.find('#lv-username').setValue('member')
    await wrapper.find('#lv-password').setValue('password')
    await wrapper.find('#lv-invitation-code').setValue('one-use-code')
    await wrapper.find('.login-form').trigger('submit.prevent')
    await flushPromises()
    expect(mockAuthApiLogin).toHaveBeenCalledWith('member', 'password', 'enterprise', 'one-use-code')
  })

  it('selectAdminLogin navigates to admin console URL', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    const originalHref = window.location.href
    // Mock window.location.href setter
    let capturedHref = ''
    Object.defineProperty(window, 'location', {
      writable: true,
      configurable: true,
      value: {
        ...window.location,
        set href(val: string) {
          capturedHref = val
        },
        get href() {
          return originalHref
        },
      },
    })
    vm.selectAdminLogin()
    expect(mockResolveAdminConsoleLoginUrl).toHaveBeenCalled()
    expect(capturedHref).toContain('/admin/login')
    // Restore
    Object.defineProperty(window, 'location', {
      writable: true,
      configurable: true,
      value: { href: originalHref },
    })
  })
})

describe('LoginView functions – startOidcLogin', () => {
  beforeEach(() => {
    resetLoginMocks(true)
  })

  it('startOidcLogin sets window.location.href to oidc start URL', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    const originalHref = window.location.href
    let capturedHref = ''
    Object.defineProperty(window, 'location', {
      writable: true,
      configurable: true,
      value: {
        ...window.location,
        set href(val: string) {
          capturedHref = val
        },
        get href() {
          return originalHref
        },
      },
    })
    vm.startOidcLogin()
    expect(capturedHref).toBe('/api/auth/oidc/start')
    // Restore
    Object.defineProperty(window, 'location', {
      writable: true,
      configurable: true,
      value: { href: originalHref },
    })
  })

  it('shows SSO button when oidcEnabled is true', async () => {
    const { wrapper } = await mountLoginView()
    await flushPromises()
    expect(wrapper.find('.login-sso').exists()).toBe(true)
  })
})

describe('LoginView functions – pollQrStatus', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockAuthApiGetOidcStatus.mockResolvedValue({ data: { enabled: false } })
    mockAuthApiIssueAuthQr.mockResolvedValue({
      data: {
        qr_id: 'test-qr',
        poll_secret: 'secret',
        expires_at: Math.floor(Date.now() / 1000) + 300,
      },
    })
    mockLoadLoginPreferences.mockReturnValue({
      rememberPassword: false,
      autoLogin: false,
      username: '',
      password: '',
    })
    mockIsAdminConsoleSpa.mockReturnValue(false)
  })

  it('pollQrStatus does nothing when qrId is empty', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.qrId = ''
    vm.qrPollSecret = ''
    await vm.pollQrStatus()
    expect(mockAuthApiPollAuthQr).not.toHaveBeenCalled()
  })

  it('pollQrStatus stops poll and sets error when QR expired (countdown <= 0)', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    await vm.startQrLogin()
    vm.qrExpiresAt = 0 // expired
    await vm.pollQrStatus()
    expect(vm.errorMessage).toBeTruthy()
    expect(vm.qrPollTimer).toBeNull()
  })

  it('pollQrStatus completes login when status is confirmed', async () => {
    mockAuthApiPollAuthQr.mockResolvedValue({
      data: { status: 'confirmed', session_id: 'confirmed-session', username: 'testuser' },
    })
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    // Start QR login first to set up state
    await vm.startQrLogin()
    await flushPromises()
    expect(vm.qrId).toBe('test-qr')
    // Now poll
    await vm.pollQrStatus()
    await flushPromises()
    expect(vm.qrPollTimer).toBeNull()
  })

  it('pollQrStatus stops poll and sets error when status is expired', async () => {
    mockAuthApiPollAuthQr.mockResolvedValue({
      data: { status: 'expired' },
    })
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    await vm.startQrLogin()
    await flushPromises()
    await vm.pollQrStatus()
    await flushPromises()
    expect(vm.qrPollTimer).toBeNull()
    expect(vm.errorMessage).toBeTruthy()
  })

  it('pollQrStatus ignores transient errors', async () => {
    mockAuthApiPollAuthQr.mockRejectedValue(new Error('network'))
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    await vm.startQrLogin()
    await flushPromises()
    const timerBefore = vm.qrPollTimer
    await vm.pollQrStatus()
    await flushPromises()
    // Timer should still be running (error was ignored)
    expect(vm.qrPollTimer).toBe(timerBefore)
  })
})

describe('LoginView functions – stopQrPoll', () => {
  beforeEach(() => {
    resetLoginMocks()
  })

  it('stopQrPoll clears interval and sets timer to null', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.qrPollTimer = 123 as any
    vm.stopQrPoll()
    expect(vm.qrPollTimer).toBeNull()
  })

  it('stopQrPoll does nothing when timer is already null', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.qrPollTimer = null
    expect(() => vm.stopQrPoll()).not.toThrow()
    expect(vm.qrPollTimer).toBeNull()
  })
})

describe('LoginView functions – applySavedLoginPreferences', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockAuthApiGetOidcStatus.mockResolvedValue({ data: { enabled: false } })
    mockIsAdminConsoleSpa.mockReturnValue(false)
  })

  it('applySavedLoginPreferences restores username and password when rememberPassword is true', async () => {
    mockLoadLoginPreferences.mockReturnValue({
      rememberPassword: true,
      autoLogin: false,
      username: 'saveduser',
      password: 'savedpass',
    })
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    expect(vm.username).toBe('saveduser')
    expect(vm.password).toBe('savedpass')
    expect(vm.rememberPassword).toBe(true)
  })

  it('applySavedLoginPreferences does not restore credentials when rememberPassword is false', async () => {
    mockLoadLoginPreferences.mockReturnValue({
      rememberPassword: false,
      autoLogin: false,
      username: 'saveduser',
      password: 'savedpass',
    })
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    expect(vm.username).toBe('')
    expect(vm.password).toBe('')
    expect(vm.rememberPassword).toBe(false)
  })
})

describe('LoginView functions – tryAutoLogin', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockAuthApiGetOidcStatus.mockResolvedValue({ data: { enabled: false } })
    mockIsAdminConsoleSpa.mockReturnValue(false)
  })

  it('tryAutoLogin triggers submitLogin when autoLogin and rememberPassword are enabled', async () => {
    mockLoadLoginPreferences.mockReturnValue({
      rememberPassword: true,
      autoLogin: true,
      username: 'autouser',
      password: 'autopass',
    })
    mockAuthApiLogin.mockResolvedValue({ success: true })
    await mountLoginView()
    await flushPromises()
    expect(mockAuthApiLogin).toHaveBeenCalledWith('autouser', 'autopass', 'enterprise', '')
  })

  it('tryAutoLogin does not trigger when autoLogin is false', async () => {
    mockLoadLoginPreferences.mockReturnValue({
      rememberPassword: true,
      autoLogin: false,
      username: 'autouser',
      password: 'autopass',
    })
    await mountLoginView()
    await flushPromises()
    expect(mockAuthApiLogin).not.toHaveBeenCalled()
  })

  it('submits and retries password login through the sole form without feature-specific authorization', async () => {
    mockLoadLoginPreferences.mockReturnValue({ rememberPassword: false, autoLogin: false, username: '', password: '' })
    mockAuthApiLogin.mockReset().mockResolvedValue({ success: false, message: 'synthetic' })
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    try {
      vm.username = 'synthetic'; vm.password = 'synthetic'
      await wrapper.vm.$nextTick()
      expect(wrapper.findAll('.login-submit')).toHaveLength(1)
      expect(wrapper.find('.login-basic').exists()).toBe(false)
      const request = mockAuthApiLogin
      const args = ['synthetic', 'synthetic', 'enterprise', '']
      await wrapper.get('.login-form').trigger('submit.prevent'); await flushPromises()
      expect(request).toHaveBeenCalledExactlyOnceWith(...args)
      expect(vm.errorMessage).toBe('synthetic')
      expect(vm.loading).toBe(false)
      expect(wrapper.get('.login-submit').attributes('disabled')).toBeUndefined()
      request.mockResolvedValueOnce({ success: true, data: { success: true, username: 'synthetic' } })
      await wrapper.get('.login-form').trigger('submit.prevent'); await flushPromises()
      expect(request).toHaveBeenNthCalledWith(2, ...args)
      expect(request).toHaveBeenCalledTimes(2)
      expect(vm.errorMessage).toBe('')
      expect(vm.loading).toBe(false)
    } finally { wrapper.unmount() }
  })
})

describe('LoginView offline password entry', () => {
  beforeEach(() => {
    resetLoginMocks()
    mockFetchProductSku.mockResolvedValue('generic')
    mockIsDesktopShell.mockReturnValue(true)
    mockHasRecentEnterpriseSessionHint.mockReturnValue(false)
    mockConsumeDesktopSessionBootstrapHint.mockResolvedValue(false)
    mockLoadLoginPreferences.mockReturnValue({
      rememberPassword: true, autoLogin: false, username: 'known-local-user', password: 'saved-password',
    })
    mockAuthApiOfflineLogin.mockResolvedValue({ success: true })
    mockAuthApiLogin.mockResolvedValue({ success: true })
  })

  it('clears cached credentials before offline submission and requires a newly entered password', async () => {
    const { wrapper, router } = await mountLoginView()
    try {
      await flushPromises()
      expect((wrapper.get('#lv-password').element as HTMLInputElement).value).toBe('saved-password')
      await wrapper.get('.login-offline').trigger('click')
      expect((wrapper.get('#lv-username').element as HTMLInputElement).value).toBe('known-local-user')
      expect((wrapper.get('#lv-password').element as HTMLInputElement).value).toBe('')
      expect(wrapper.get('.login-submit').text()).toBe('离线登录')
      expect(wrapper.find('.login-options').exists()).toBe(false)
      expect(mockAuthApiOfflineLogin).not.toHaveBeenCalled()
      await wrapper.get('.login-form').trigger('submit')
      expect(mockAuthApiOfflineLogin).not.toHaveBeenCalled()
      await wrapper.get('#lv-password').setValue('retyped-password')
      const vm = wrapper.vm as any
      vm.autoLogin = true
      await vm.tryAutoLogin()
      expect(mockAuthApiOfflineLogin).not.toHaveBeenCalled()
      await wrapper.get('.login-form').trigger('submit')
      await flushPromises()
      expect(mockAuthApiOfflineLogin).toHaveBeenCalledExactlyOnceWith('known-local-user', 'retyped-password')
      expect(mockAuthApiLogin).not.toHaveBeenCalled()
      expect(mockAuthApiIssueAuthQr).not.toHaveBeenCalled()
      expect(mockSaveLoginPreferences).not.toHaveBeenCalled()
      expect(router.currentRoute.value.path).toBe('/')
    } finally { wrapper.unmount() }
  })

  it('returns to online password login without carrying over the offline password', async () => {
    const { wrapper } = await mountLoginView()
    try {
      await flushPromises()
      await wrapper.get('.login-offline').trigger('click')
      await wrapper.get('#lv-password').setValue('offline-password')
      await wrapper.findAll('[role="tab"]')[0].trigger('click')
      expect((wrapper.get('#lv-password').element as HTMLInputElement).value).toBe('')
      await wrapper.get('#lv-password').setValue('online-password')
      await wrapper.get('.login-form').trigger('submit')
      await flushPromises()
      expect(mockAuthApiLogin).toHaveBeenCalledExactlyOnceWith('known-local-user', 'online-password', 'enterprise', '')
      expect(mockAuthApiOfflineLogin).not.toHaveBeenCalled()
    } finally { wrapper.unmount() }
  })
})

describe('LoginView desktop session restore', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockFetchProductSku.mockResolvedValue('enterprise')
    mockIsDesktopShell.mockReturnValue(true)
    mockHasRecentEnterpriseSessionHint.mockReturnValue(true)
    mockConsumeDesktopSessionBootstrapHint.mockResolvedValue(false)
    mockAuthApiGetOidcStatus.mockResolvedValue({ data: { enabled: false } })
    mockLoadLoginPreferences.mockReturnValue({
      rememberPassword: true,
      autoLogin: true,
      username: 'autouser',
      password: 'autopass',
    })
  })

  it('enters the prior desktop workspace before the saved-password auto-login request', async () => {
    const { router } = await mountLoginView({ redirect: '/settings' })
    await flushPromises()

    expect(router.currentRoute.value.fullPath).toBe('/settings')
    expect(mockAuthApiLogin).not.toHaveBeenCalled()
    expect(mockAuthApiGetOidcStatus).not.toHaveBeenCalled()
  })

  it('does not resume a desktop session when the route carries an auth error', async () => {
    mockLoadLoginPreferences.mockReturnValue({
      rememberPassword: false,
      autoLogin: false,
      username: '',
      password: '',
    })
    const { router } = await mountLoginView({ redirect: '/settings', error: '重新登录' })
    await flushPromises()

    expect(router.currentRoute.value.name).toBe('login')
    expect(mockAuthApiGetOidcStatus).toHaveBeenCalled()
  })

  it("uses Electron's one-shot persisted-cookie hint when localStorage is unavailable", async () => {
    mockHasRecentEnterpriseSessionHint.mockReturnValue(false)
    mockConsumeDesktopSessionBootstrapHint.mockResolvedValue(true)

    const { router } = await mountLoginView({ redirect: '/settings' })
    await flushPromises()

    expect(router.currentRoute.value.fullPath).toBe('/settings')
    expect(mockConsumeDesktopSessionBootstrapHint).toHaveBeenCalledOnce()
    expect(mockAuthApiLogin).not.toHaveBeenCalled()
  })
})

describe('LoginView functions – switchLoginMode to qr', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockAuthApiGetOidcStatus.mockResolvedValue({ data: { enabled: false } })
    mockAuthApiIssueAuthQr.mockResolvedValue({
      data: {
        qr_id: 'test-qr',
        poll_secret: 'secret',
        expires_at: Math.floor(Date.now() / 1000) + 300,
      },
    })
    mockLoadLoginPreferences.mockReturnValue({
      rememberPassword: false,
      autoLogin: false,
      username: '',
      password: '',
    })
    mockIsAdminConsoleSpa.mockReturnValue(false)
  })

  it('switchLoginMode to qr starts QR login and generates qrDataUrl', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.switchLoginMode('qr')
    await flushPromises()
    expect(vm.loginMode).toBe('qr')
    expect(vm.qrId).toBe('test-qr')
    expect(vm.qrDataUrl).toBeTruthy()
    expect(vm.qrPollTimer).not.toBeNull()
  })

  it('switchLoginMode from qr to password stops poll and clears qrDataUrl', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    // Start QR mode first
    vm.switchLoginMode('qr')
    await flushPromises()
    expect(vm.qrDataUrl).toBeTruthy()
    // Switch back to password
    vm.switchLoginMode('password')
    await flushPromises()
    expect(vm.loginMode).toBe('password')
    expect(vm.qrDataUrl).toBe('')
    expect(vm.qrPollTimer).toBeNull()
  })

  it('switchLoginMode clears errorMessage and altLoginHint', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.errorMessage = 'some error'
    vm.altLoginHint = 'some hint'
    vm.switchLoginMode('password')
    expect(vm.errorMessage).toBe('')
    expect(vm.altLoginHint).toBe('')
  })
})

it('rejects unsupported phone mode without issuing a login request', async () => {
  resetLoginMocks()
  const { wrapper } = await mountLoginView()
  const vm = wrapper.vm as any
  vm.switchLoginMode('phone')
  expect(vm.loginMode).toBe('password')
  vm.username = 'user'; vm.password = 'password'; vm.loginMode = 'phone'
  expect(vm.canSubmit).toBe(false)
  await vm.submitLogin()
  expect(mockAuthApiLogin).not.toHaveBeenCalled()
  wrapper.unmount()
})

describe('LoginView functions – peelNestedLoginRedirect edge cases', () => {
  beforeEach(() => {
    resetLoginMocks()
  })

  it('redirectPath returns / for redirect starting with //', async () => {
    const { wrapper } = await mountLoginView({ redirect: '//evil.com' })
    const vm = wrapper.vm as any
    expect(vm.redirectPath).toBe('/')
  })

  it('redirectPath returns / for redirect starting with /login', async () => {
    const { wrapper } = await mountLoginView({ redirect: '/login' })
    const vm = wrapper.vm as any
    expect(vm.redirectPath).toBe('/')
  })

  it('redirectPath returns / for non-string redirect', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    expect(vm.redirectPath).toBe('/')
  })

  it('redirectPath returns valid path for normal redirect', async () => {
    const { wrapper } = await mountLoginView({ redirect: '/settings' })
    const vm = wrapper.vm as any
    expect(vm.redirectPath).toBe('/settings')
  })

  it('redirectPath peels nested /login?redirect=... redirects', async () => {
    const { wrapper } = await mountLoginView({
      redirect: '/login?redirect=' + encodeURIComponent('/dashboard'),
    })
    const vm = wrapper.vm as any
    expect(vm.redirectPath).toBe('/dashboard')
  })

  it('redirectPath returns / when nested redirect chain is too deep', async () => {
    const { wrapper } = await mountLoginView({
      redirect: '/login?redirect=' + encodeURIComponent('/login?redirect=' + encodeURIComponent('/login')),
    })
    const vm = wrapper.vm as any
    expect(vm.redirectPath).toBe('/')
  })
})

describe('LoginView functions – canSubmit computed', () => {
  beforeEach(() => {
    resetLoginMocks()
  })

  it('canSubmit returns false when loading', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.username = 'user'
    vm.password = 'pass'
    vm.loading = true
    expect(vm.canSubmit).toBe(false)
  })

  it('canSubmit returns false in qr mode', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.loginMode = 'qr'
    expect(vm.canSubmit).toBe(false)
  })

  it('disabling rememberPassword also disables autoLogin', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.rememberPassword = true
    vm.autoLogin = true
    await wrapper.vm.$nextTick()
    vm.rememberPassword = false
    await wrapper.vm.$nextTick()
    expect(vm.autoLogin).toBe(false)
  })

  it('enabling autoLogin also enables rememberPassword', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.rememberPassword = false
    vm.autoLogin = false
    await wrapper.vm.$nextTick()
    vm.autoLogin = true
    await wrapper.vm.$nextTick()
    expect(vm.rememberPassword).toBe(true)
  })
})

describe('LoginView functions – admin login entry notice', () => {
  beforeEach(() => {
    resetLoginMocks()
    mockIsAdminConsoleSpa.mockReturnValue(true)
  })

  it('shows a neutral admin prompt before submission and a real error only after failure', async () => {
    mockAuthApiLogin.mockResolvedValue({ success: false, message: 'Invalid credentials' })
    const { wrapper } = await mountLoginView({ notice: 'admin-login-required', redirect: '/settings' })
    try {
      await flushPromises()
      const notice = wrapper.get('[data-testid="admin-login-notice"]')
      expect(notice.text()).toBe('请先登录管理员账号')
      expect(notice.attributes('role')).toBe('status')
      expect(wrapper.find('[data-testid="login-error"]').exists()).toBe(false)
      expect(wrapper.get('#lv-username').attributes('aria-invalid')).toBeUndefined()
      expect(wrapper.get('#lv-password').attributes('aria-invalid')).toBeUndefined()
      expect(mockAuthApiLogin).not.toHaveBeenCalled()

      await wrapper.get('#lv-username').setValue('admin')
      await wrapper.get('#lv-password').setValue('wrong-password')
      await wrapper.get('.login-form').trigger('submit')
      await flushPromises()
      expect(mockAuthApiLogin).toHaveBeenCalledOnce()
      expect(wrapper.get('[data-testid="login-error"]').text()).toContain('Invalid credentials')
      expect(wrapper.get('[data-testid="login-error"]').attributes('role')).toBe('alert')
      expect(wrapper.find('[data-testid="admin-login-notice"]').exists()).toBe(false)
    } finally { wrapper.unmount() }
  })
})

describe('LoginView functions – OIDC callback handling', () => {
  beforeEach(() => {
    resetLoginMocks()
  })

  it('oidc=ok query param triggers completeLoginSuccess', async () => {
    mockAuthApiLogin.mockResolvedValue({ success: true })
    const { router } = await mountLoginView({ oidc: 'ok' })
    await flushPromises()
    expect(router.currentRoute.value.path).not.toBe('/login')
  })

  it('oidc_error query param sets errorMessage', async () => {
    const { wrapper } = await mountLoginView({
      oidc_error: 'auth_failed',
      oidc_message: 'SSO authentication failed',
    })
    await flushPromises()
    const vm = wrapper.vm as any
    expect(vm.errorMessage).toBe('SSO authentication failed')
  })

  it('oidc_error without oidc_message uses default error', async () => {
    const { wrapper } = await mountLoginView({ oidc_error: 'auth_failed' })
    await flushPromises()
    const vm = wrapper.vm as any
    expect(vm.errorMessage).toBeTruthy()
  })
})

describe('LoginView functions – formatLoginFailurePayload edge cases', () => {
  beforeEach(() => {
    resetLoginMocks()
  })

  it('submitLogin with failed login sets errorMessage from payload message', async () => {
    mockAuthApiLogin.mockResolvedValue({
      success: false,
      message: 'Invalid credentials',
      error_id: 'err-123',
    })
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.username = 'testuser'
    vm.password = 'wrongpass'
    await vm.submitLogin()
    await flushPromises()
    expect(vm.errorMessage).toContain('Invalid credentials')
    expect(vm.errorMessage).not.toContain('err-123')
  })

  it('submitLogin with failed login sets errorMessage from error.code', async () => {
    mockAuthApiLogin.mockResolvedValue({
      success: false,
      error: { code: 'MARKET_AUTH_FAILED', message: 'Market auth failed' },
    })
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.username = 'testuser'
    vm.password = 'wrongpass'
    await vm.submitLogin()
    await flushPromises()
    expect(vm.errorMessage).toContain('Market auth failed')
  })

  it('submitLogin with failed login uses default error when no message', async () => {
    mockAuthApiLogin.mockResolvedValue({
      success: false,
      error_id: 'err-456',
    })
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.username = 'testuser'
    vm.password = 'wrongpass'
    await vm.submitLogin()
    await flushPromises()
    expect(vm.errorMessage).toBeTruthy()
    expect(vm.errorMessage).not.toContain('err-456')
  })

  it('submitLogin catches ApiError and formats error from error.data', async () => {
    // Use the mocked ApiError so instanceof check passes
    const { ApiError } = await import('@/api')
    const apiError = new ApiError('API error', {
      message: 'API error message',
      error_id: 'api-err',
    })
    mockAuthApiLogin.mockRejectedValue(apiError)
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.username = 'testuser'
    vm.password = 'wrongpass'
    await vm.submitLogin()
    await flushPromises()
    expect(vm.errorMessage).toContain('API error message')
  })

  it('submitLogin catches generic error and sets default message', async () => {
    mockAuthApiLogin.mockRejectedValue(new Error('network error'))
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.username = 'testuser'
    vm.password = 'wrongpass'
    await vm.submitLogin()
    await flushPromises()
    expect(vm.errorMessage).toBeTruthy()
  })

  it('submitLogin does nothing when canSubmit is false', async () => {
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    vm.username = ''
    vm.password = ''
    await vm.submitLogin()
    await flushPromises()
    expect(mockAuthApiLogin).not.toHaveBeenCalled()
    expect(vm.errorMessage).toBeTruthy()
  })

  it('keeps the submit button enabled and shows a stable empty-field alert', async () => {
    const { wrapper } = await mountLoginView()
    const button = wrapper.get('.login-submit')
    expect(button.attributes('disabled')).toBeUndefined()
    await wrapper.get('.login-form').trigger('submit')
    await flushPromises()
    expect(mockAuthApiLogin).not.toHaveBeenCalled()
    const alert = wrapper.get('[data-testid="login-error"]')
    expect(alert.text()).toContain('请输入账号和密码')
    expect(wrapper.get('#lv-username').attributes('aria-invalid')).toBe('true')
    expect(wrapper.get('#lv-password').attributes('aria-invalid')).toBe('true')
    await wrapper.find('#lv-username').setValue('wuxinghua1')
    await wrapper.get('.login-form').trigger('submit')
    expect(wrapper.get('[data-testid="login-error"]').text()).toContain('请输入账号和密码')
    expect(wrapper.get('#lv-username').attributes('aria-invalid')).toBeUndefined()
    expect(wrapper.get('#lv-password').attributes('aria-invalid')).toBe('true')
  })
})

describe('LoginView functions – startQrLogin error handling', () => {
  beforeEach(() => {
    resetLoginMocks()
  })

  it('startQrLogin sets errorMessage on failure', async () => {
    mockAuthApiIssueAuthQr.mockRejectedValue(new Error('QR generate failed'))
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    await vm.startQrLogin()
    await flushPromises()
    expect(vm.errorMessage).toBeTruthy()
  })

  it('shows the QR issue error and clears it when refreshing successfully', async () => {
    mockAuthApiIssueAuthQr.mockRejectedValueOnce(new Error('QR generate failed'))
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    try {
      vm.switchLoginMode('qr')
      await flushPromises()
      const panel = wrapper.get('.login-qr-panel')
      expect(vm.errorMessage).toBeTruthy()
      expect(panel.get('[role="alert"]').text()).toContain(vm.errorMessage)
      expect(panel.find('img').exists()).toBe(false)
      mockAuthApiIssueAuthQr.mockResolvedValueOnce({
        data: { qr_id: 'fresh', poll_secret: 'secret', expires_at: Math.floor(Date.now() / 1000) + 300 },
      })
      await panel.get('button').trigger('click')
      await flushPromises()
      expect(panel.find('[role="alert"]').exists()).toBe(false)
      expect(panel.find('img').exists()).toBe(true)
    } finally { wrapper.unmount() }
  })

  it.each(['local', 'server'])('shows the %s QR expiry and hides the stale image', async (source) => {
    mockAuthApiIssueAuthQr.mockResolvedValue({
      data: { qr_id: 'test-qr', poll_secret: 'secret', expires_at: Math.floor(Date.now() / 1000) + 300 },
    })
    mockAuthApiPollAuthQr.mockResolvedValue({ data: { status: 'expired' } })
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    try {
      vm.switchLoginMode('qr')
      await flushPromises()
      const panel = wrapper.get('.login-qr-panel')
      expect(panel.find('img').exists()).toBe(true)
      if (source === 'local') vm.qrExpiresAt = 0
      await vm.pollQrStatus()
      await flushPromises()
      expect(vm.errorMessage).toBeTruthy()
      expect(panel.get('[role="alert"]').text()).toContain(vm.errorMessage)
      expect(panel.find('img').exists()).toBe(false)
      expect(vm.qrPollTimer).toBeNull()
    } finally { wrapper.unmount() }
  })

  it('refreshes the countdown on the existing poll even while a request is in flight', async () => {
    const now = Math.floor(Date.now() / 1000)
    const clock = vi.spyOn(Date, 'now').mockReturnValue(now * 1000)
    mockAuthApiIssueAuthQr.mockResolvedValue({
      data: { qr_id: 'test-qr', poll_secret: 'secret', expires_at: now + 30 },
    })
    let finish!: (value: unknown) => void
    mockAuthApiPollAuthQr.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    try {
      vm.switchLoginMode('qr')
      await flushPromises()
      expect(vm.qrCountdown).toBe(30)
      const pending = vm.pollQrStatus()
      clock.mockReturnValue((now + 10) * 1000)
      await vm.pollQrStatus()
      expect(vm.qrCountdown).toBe(20)
      expect(mockAuthApiPollAuthQr).toHaveBeenCalledTimes(1)
      finish({ data: { status: 'pending' } })
      await pending
      expect(wrapper.get('.login-qr-panel').find('[role="alert"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
      clock.mockRestore()
    }
  })

  it('startQrLogin handles response without data wrapper', async () => {
    mockAuthApiIssueAuthQr.mockResolvedValue({
      qr_id: 'direct-qr',
      poll_secret: 'direct-secret',
      expires_at: Math.floor(Date.now() / 1000) + 300,
    })
    const { wrapper } = await mountLoginView()
    const vm = wrapper.vm as any
    await vm.startQrLogin()
    await flushPromises()
    expect(vm.qrId).toBe('direct-qr')
    expect(vm.qrPollSecret).toBe('direct-secret')
  })
})

it('OTP entry sanitizes input, handles deletion and paste, and preserves its disabled state', async () => {
  const { default: OtpCells } = await vi.importActual<{ default: import('vue').Component }>('@/components/OtpCells.vue')
  const wrapper = mount(OtpCells, { props: { modelValue: '', length: 4 } })
  const input = wrapper.get('input')
  await input.setValue('a12b345')
  expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['1234'])
  await wrapper.setProps({ modelValue: '1x2' })
  expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['12'])
  expect(wrapper.findAll('.otp-cells__cell').map((cell) => cell.text())).toEqual(['1', '2', '', ''])
  await wrapper.setProps({ modelValue: '1234' })
  await input.trigger('keydown', { key: 'Backspace' })
  expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['123'])
  const blur = vi.spyOn(input.element, 'blur')
  const paste = new Event('paste', { cancelable: true })
  Object.defineProperty(paste, 'clipboardData', { value: { getData: () => 'a98b765' } })
  input.element.dispatchEvent(paste)
  await wrapper.vm.$nextTick()
  expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['9876'])
  expect(paste.defaultPrevented).toBe(true)
  expect(blur).toHaveBeenCalledOnce()
  await wrapper.setProps({ modelValue: '', disabled: true })
  const count = wrapper.emitted('update:modelValue')?.length
  await input.trigger('keydown', { key: 'Backspace' })
  await input.trigger('keydown', { key: 'Enter' })
  input.element.dispatchEvent(new Event('paste', { cancelable: true }))
  expect(wrapper.emitted('update:modelValue')).toHaveLength(count ?? 0)
  expect(input.attributes('disabled')).toBeDefined()
  wrapper.unmount()
})
