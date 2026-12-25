import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const adminRoot = fileURLToPath(new URL('..', import.meta.url))
const src = path.join(adminRoot, 'src')
const tokensFile = path.join(src, 'styles/admin-tokens.css')
const themeFile = path.join(src, 'styles/adminTheme.css')
const motionFile = path.join(src, 'styles/adminMotion.css')

function walk(dir, result = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const target = path.join(dir, entry.name)
    if (entry.isDirectory()) walk(target, result)
    else result.push(target)
  }
  return result
}

function stylesOf(file) {
  if (file.endsWith('.vue')) {
    return [...fs.readFileSync(file, 'utf8').matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)].map(match => match[1]).join('\n')
  }
  return file.endsWith('.css') ? fs.readFileSync(file, 'utf8') : ''
}

const rel = file => path.relative(src, file).split(path.sep).join('/')
const files = walk(src).filter(file => /\.(vue|css|ts)$/.test(file))
const definedTokens = new Set(
  [...fs.readFileSync(tokensFile, 'utf8').matchAll(/(--admin-[a-z0-9-]+)\s*:/g)].map(match => match[1]),
)

test('all admin platform tokens referenced by components are defined', () => {
  const missing = new Map()
  for (const file of files) {
    const text = fs.readFileSync(file, 'utf8')
    for (const [, name] of text.matchAll(/var\((--admin-[a-z0-9-]+)/g)) {
      if (!definedTokens.has(name)) {
        missing.set(name, [...(missing.get(name) || []), rel(file)])
      }
    }
  }
  assert.deepEqual(
    [...missing.keys()],
    [],
    `undefined admin tokens: ${[...missing].map(([name, owners]) => `${name} (${owners[0]})`).join(', ')}`,
  )
})

test('every admin page adopts the platform page shell', () => {
  const fragments = new Set(['CustomerServiceSharedRepair.vue', 'SolutionReception.vue', 'SolutionReceptionQueue.vue'])
  const viewsDir = path.join(src, 'views')
  for (const name of fs.readdirSync(viewsDir).filter(entry => entry.endsWith('.vue') && !fragments.has(entry))) {
    const text = fs.readFileSync(path.join(viewsDir, name), 'utf8')
    assert.match(text, /page-content/, `${name} is missing the platform page-content shell`)
  }
})

test('platform base controls and motion states cover all admin pages', () => {
  const theme = fs.readFileSync(themeFile, 'utf8')
  for (const snippet of [
    'button, [role="button"]):not([class])',
    'input:not([class])',
    'select:not([class])',
    'textarea:not([class])',
    'input[type="checkbox"]',
    ':disabled',
    ':focus-visible',
    '--admin-hairline',
  ]) {
    assert.ok(theme.includes(snippet), `adminTheme.css missing platform rule: ${snippet}`)
  }
  const motion = fs.readFileSync(motionFile, 'utf8')
  for (const snippet of [
    '#app .page-content > .page-header',
    '#app .page-content :is(.btn, .cs-btn, .refresh-button)',
    'prefers-reduced-motion',
    '#app .page-content *',
  ]) {
    assert.ok(motion.includes(snippet), `adminMotion.css missing platform rule: ${snippet}`)
  }
})

test('admin component styles use platform palette tokens instead of legacy raw semantic colors', () => {
  const exempt = new Set(['styles/admin-tokens.css', 'components/workflow/DutyRosterGraphPanel.css'])
  const forbidden = [
    '#64748b', '#172033', '#1890ff', '#1677ff', '#f8fafc', '#ffa39e',
    '#fff1f0', '#e2e8f0', '#475569', '#f1f5f9', '#d0d7e2', '#e8f3ff',
  ]
  const offenders = []
  for (const file of files) {
    const relative = rel(file)
    if (exempt.has(relative)) continue
    const styles = stylesOf(file).toLowerCase()
    for (const color of forbidden) {
      if (new RegExp(`${color}(?![0-9a-f])`).test(styles)) offenders.push(`${relative}:${color}`)
    }
  }
  assert.deepEqual(offenders, [])
})
