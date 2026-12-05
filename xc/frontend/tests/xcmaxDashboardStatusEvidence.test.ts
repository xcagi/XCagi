import { existsSync, realpathSync, statSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { expect, it, vi, afterEach } from 'vitest'

// Match the external dashboard root used by the host's Web static mount.
async function loadDashboard() {
  const productRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')
  const requested = resolve(process.env.XCMAX_MONOREPO_ROOT?.trim() || productRoot)
  const root = existsSync(requested) ? realpathSync(requested) : requested
  const html = resolve(root, 'XCAGI-Full-Pipeline.html')
  const entry = resolve(root, 'docs/xcagi-dashboard/app.js')
  const originalFile = (file: string) =>
    statSync(file, { throwIfNoEntry: false })?.isFile() && realpathSync(file) === file
  if (!originalFile(html) || !originalFile(entry)) {
    throw new Error(
      `Dashboard evidence requires XCMAX_MONOREPO_ROOT with XCAGI-Full-Pipeline.html and docs/xcagi-dashboard/app.js (checked ${root})`,
    )
  }
  const url = pathToFileURL(entry).href
  await import(/* @vite-ignore */ url)
}

function node(tag: string, id = '', className = '', text = '') {
  const el = document.createElement(tag)
  Object.assign(el, { id, className, textContent: text })
  return el
}
afterEach(() => { document.body.replaceChildren(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.clearAllTimers(); vi.useRealTimers() })
it('updates acquisition steps without writing the partner line percentage', async () => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', vi.fn(async (url) => ({ ok: true, headers: new Headers(),
    json: async () => String(url).includes('operations') ? { steps: { O1: { status: 'done' } } } : null })))
  const step = node('div', '', 'ops-step-node')
  step.dataset.opsStep = 'O1'
  step.append(node('i', '', 'node-dot'), node('b', '', 'node-tag'))
  const refresh = node('button', 'btn-refresh-health')
  document.body.append(node('div', 'ops-loop-progress-num', '', '75%'), step, refresh)
  await loadDashboard()
  document.dispatchEvent(new Event('DOMContentLoaded'))
  refresh.click()
  await vi.waitFor(() => expect(document.querySelector('.node-dot')?.classList.contains('done')).toBe(true))
  expect(document.querySelector('.node-dot')?.classList.contains('done')).toBe(true)
  expect(document.getElementById('ops-loop-progress-num')?.textContent).toBe('75%')
})
it('shows an unknown roster when no report loaded, preserving reported zero', async () => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  let report: object | null = null
  vi.stubGlobal('fetch', vi.fn(async (url) => ({ ok: true, headers: new Headers(),
    json: async () => String(url).includes('xcmax-step-employee-coverage') ? report : null })))
  document.body.append(node('div', 's-workflow', 'section'), node('div', 'emp-wf-roster'), node('div', 'emp-wf-tagline'))
  await loadDashboard()
  const go = (window as unknown as { go: (tab: string) => void }).go
  go('workflow')
  await vi.waitFor(() => expect(document.getElementById('emp-wf-roster')?.textContent).toBe('—'))
  report = { roster_count: 0, roster_in_steps_count: 0 }
  go('workflow')
  await vi.waitFor(() => expect(document.getElementById('emp-wf-roster')?.textContent).toBe('0'))
})
