import { describe, it, expect, vi, beforeEach } from 'vitest'
import { createRouter, createMemoryHistory } from 'vue-router'
import { aiopenCursorEnabled, aiopenCursorSessionId, setAiOpenCursorEnabled, initAiOpenCursor, useAiOpenCursor } from './useAiOpenCursor'

vi.mock('@/utils/apiBase', () => ({
  getApiBase: () => 'http://127.0.0.1:5000',
}))

describe('useAiOpenCursor', () => {
  beforeEach(() => {
    localStorage.clear()
    aiopenCursorEnabled.value = false
  })

  it('setAiOpenCursorEnabled toggles ref and localStorage', () => {
    setAiOpenCursorEnabled(true)
    expect(aiopenCursorEnabled.value).toBe(true)
    expect(localStorage.getItem('xcagi_aiopen_remote_control')).toBe('1')
    setAiOpenCursorEnabled(false)
    expect(aiopenCursorEnabled.value).toBe(false)
  })

  it('initAiOpenCursor stores router reference', () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/', component: { template: '<div />' } }],
    })
    expect(() => initAiOpenCursor(router)).not.toThrow()
  })

  it('useAiOpenCursor returns cursor state API', () => {
    const api = useAiOpenCursor()
    expect(api.enabled).toBeDefined()
    expect(typeof api.setEnabled).toBe('function')
  })

  it('marks the admin shell in the WebSocket URL so the session cookie is selected', () => {
    const sockets: Array<{ url: string; close: () => void }> = []
    class FakeWebSocket {
      url: string
      onopen: (() => void) | null = null
      onmessage: ((event: MessageEvent) => void) | null = null
      onclose: (() => void) | null = null
      onerror: (() => void) | null = null

      constructor(url: string) {
        this.url = url
        sockets.push(this)
      }

      close() {}
      send() {}
    }
    vi.stubGlobal('WebSocket', FakeWebSocket)
    vi.stubEnv('VITE_XCMAX_ADMIN_CONSOLE', '1')
    setAiOpenCursorEnabled(false)
    localStorage.removeItem('xcagi_aiopen_remote_control')
    aiopenCursorSessionId.value = ''

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/', component: { template: '<div />' } }],
    })
    initAiOpenCursor(router)

    expect(sockets).toHaveLength(1)
    expect(sockets[0].url).toBe('ws://127.0.0.1:5000/api/aiopen/ws?client_shell=admin')
    setAiOpenCursorEnabled(false)
    vi.unstubAllGlobals()
    vi.unstubAllEnvs()
  })
})
