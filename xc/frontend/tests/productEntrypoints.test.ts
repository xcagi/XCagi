import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const startup = vi.hoisted(() => ({
  adminDefaults: vi.fn(),
  enterpriseDefaults: vi.fn(),
  editionDefaults: vi.fn(),
  stability: vi.fn(),
  mount: vi.fn(async () => {}),
  desktopErrors: vi.fn(),
  desktopHealth: vi.fn(),
  reportFault: vi.fn(),
  heartbeat: vi.fn(),
  registerWorker: vi.fn(),
  clearWorkers: vi.fn(),
}))

vi.mock('../src/mountApplication', () => ({ mountApplication: startup.mount }))
vi.mock('../src/constants/platformShellMode', () => ({
  bootstrapAdminConsoleShellDefaults: startup.adminDefaults,
  bootstrapEnterpriseShellDefaults: startup.enterpriseDefaults,
  bootstrapEditionDefaults: startup.editionDefaults,
}))
vi.mock('../src/api/sessionRefresh', () => ({ installStabilityClient: startup.stability }))
vi.mock('../src/utils/desktopRendererErrors', () => ({
  installDesktopRendererErrorReporting: startup.desktopErrors,
  reportDesktopRendererFault: startup.reportFault,
}))
vi.mock('../src/utils/desktopDeviceHeartbeat', () => ({ installDesktopDeviceHeartbeat: startup.heartbeat }))
vi.mock('../src/utils/networkStability', () => ({ installBackendHealthBridge: startup.desktopHealth }))
vi.mock('../src/utils/serviceWorker', () => ({
  initServiceWorker: startup.registerWorker,
  unregisterStaleServiceWorkers: startup.clearWorkers,
}))
vi.mock('../src/router', () => ({ default: {} }))
vi.mock('../src/stores/tutorial', () => ({ bindTutorialRouter: vi.fn() }))

beforeEach(() => {
  vi.resetModules()
  vi.clearAllMocks()
})

afterEach(() => {
  document.documentElement.classList.remove('xcmax-admin-shell')
  window.history.replaceState(null, '', '/')
})

it('opens the management login without starting enterprise or desktop services', async () => {
  window.history.replaceState(null, '', '/admin/login')
  await import('../../admin-console/src/main')

  expect(document.documentElement.classList.contains('xcmax-admin-shell')).toBe(true)
  expect(startup.adminDefaults).toHaveBeenCalledOnce()
  expect(startup.editionDefaults).toHaveBeenCalledOnce()
  expect(startup.stability).toHaveBeenCalledOnce()
  expect(startup.mount).toHaveBeenCalledExactlyOnceWith()
  expect(startup.enterpriseDefaults).not.toHaveBeenCalled()
  expect(startup.desktopErrors).not.toHaveBeenCalled()
  expect(startup.desktopHealth).not.toHaveBeenCalled()
  expect(startup.heartbeat).not.toHaveBeenCalled()
  expect(startup.registerWorker).not.toHaveBeenCalled()
  expect(startup.clearWorkers).not.toHaveBeenCalled()
})

it('starts the enterprise shell and waits for its mount before the desktop heartbeat', async () => {
  let mounted!: () => void
  startup.mount.mockImplementationOnce(() => new Promise<void>(resolve => { mounted = resolve }))
  await import('../src/main')

  expect(document.documentElement.classList.contains('xcmax-admin-shell')).toBe(false)
  expect(startup.adminDefaults).not.toHaveBeenCalled()
  expect(startup.enterpriseDefaults).toHaveBeenCalledOnce()
  expect(startup.editionDefaults).toHaveBeenCalledOnce()
  expect(startup.stability).toHaveBeenCalledOnce()
  expect(startup.desktopErrors).toHaveBeenCalledOnce()
  expect(startup.desktopHealth).toHaveBeenCalledOnce()
  expect(startup.mount).toHaveBeenCalledExactlyOnceWith(startup.reportFault)
  expect(startup.clearWorkers).toHaveBeenCalledOnce()
  expect(startup.heartbeat).not.toHaveBeenCalled()
  mounted()
  await vi.waitFor(() => expect(startup.heartbeat).toHaveBeenCalledOnce())
})
