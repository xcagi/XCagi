import { mkdirSync, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { modViewsDir } from '../vite.shared-alias.js'

let root
let frontend
const views = path.join('sample', 'frontend', 'views')
beforeEach(() => {
  root = mkdtempSync(path.join(tmpdir(), 'mod-views-'))
  frontend = path.join(root, 'frontend')
})
afterEach(() => rmSync(root, { recursive: true, force: true }))

it.each(['foundation', 'system', 'industry', 'custom', 'bridge', 'employees', 'tools'])(
  'prefers the editable %s package over the installed projection',
  layer => {
    mkdirSync(path.join(root, 'XCAGI', 'mods', views), { recursive: true })
    const actual = path.join(root, 'mods', layer, views)
    mkdirSync(actual, { recursive: true })
    expect(modViewsDir(frontend, 'sample')).toBe(actual)
  },
)

it('supports flat installations only for consumers that use that fallback', () => {
  const installed = path.join(root, 'XCAGI', 'mods', views)
  const flat = path.join(root, 'mods', views)
  mkdirSync(installed, { recursive: true })
  expect(modViewsDir(frontend, 'sample')).toBe(installed)
  expect(modViewsDir(frontend, 'sample', { installedFallback: false })).toBe(flat)
  mkdirSync(flat, { recursive: true })
  expect(modViewsDir(frontend, 'sample')).toBe(flat)
})
