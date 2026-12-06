import { existsSync, readFileSync, realpathSync, statSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { Script } from 'node:vm'
import { JSDOM } from 'jsdom'
import { afterEach, expect, it, vi } from 'vitest'

let page: JSDOM | undefined

// The host serves the original dashboard as HTML with a deferred classic script.
async function loadDashboard(responseFor: (url: string) => unknown, prepare?: (doc: Document) => void) {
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
  page = new JSDOM(readFileSync(html, 'utf8'), {
    url: 'http://localhost:5011/', runScripts: 'outside-only', pretendToBeVisual: true,
  })
  const { document } = page.window
  prepare?.(document)
  const shipped = Array.from(document.scripts).some(script =>
    new URL(script.src || '/', document.URL).pathname === '/docs/xcagi-dashboard/app.js',
  )
  expect(shipped).toBe(true)
  page.window.scrollTo = () => {}
  page.window.fetch = async input => Response.json(responseFor(String(input)))
  const ready = new Promise<void>(done => document.addEventListener('DOMContentLoaded', () => done(), { once: true }))
  new Script(readFileSync(entry, 'utf8'), { filename: entry }).runInContext(page.getInternalVMContext())
  await ready
  return page.window
}

afterEach(() => { page?.window.close(); page = undefined })

it.each(['grid', 'vertical'])('updates acquisition steps in %s layout without changing the partner percentage', async layout => {
  let status = 'blocked'
  const { document } = await loadDashboard(
    url => url.includes('operations') ? { steps: { O1: { status } } } : null,
    doc => {
      if (layout === 'vertical') {
        doc.querySelector('.ops-step-node[data-ops-step="O1"]')!.closest('.s-axis')!.classList.remove('s-axis')
      }
    },
  )
  const step = document.querySelector('.ops-step-node[data-ops-step="O1"]')!
  const tag = step.querySelector('.node-tag')!
  const dot = step.querySelector('.node-dot')
  const refresh = document.getElementById('btn-refresh-health')!
  const partner = document.getElementById('ops-loop-progress-num')!
  expect(!!dot).toBe(layout === 'vertical')
  expect(partner.textContent).toBe('75%')
  refresh.click()
  await vi.waitFor(() => expect(tag.textContent).toBe('待补'))
  expect(tag.classList.contains('missing')).toBe(true)
  if (dot) expect(dot.classList.contains('missing')).toBe(true)
  status = 'done'
  refresh.click()
  await vi.waitFor(() => expect(tag.textContent).toBe('已做'))
  expect(tag.classList.contains('done')).toBe(true)
  if (dot) expect(dot.classList.contains('done')).toBe(true)
  expect(partner.textContent).toBe('75%')
})

it('shows an unknown roster when no report loaded, preserving reported zero', async () => {
  let report: object | null = null
  const window = await loadDashboard(url => url.includes('xcmax-step-employee-coverage') ? report : null)
  const roster = window.document.getElementById('emp-wf-roster')!
  roster.textContent = 'previous report'
  window.go('workflow')
  await vi.waitFor(() => expect(roster.textContent).toBe('—'))
  report = { roster_count: 0, roster_in_steps_count: 0 }
  window.go('workflow')
  await vi.waitFor(() => expect(roster.textContent).toBe('0'))
})
