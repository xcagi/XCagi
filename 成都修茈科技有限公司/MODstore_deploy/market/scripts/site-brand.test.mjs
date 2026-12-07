import { existsSync, readFileSync } from 'node:fs'
import assert from 'node:assert/strict'
import { test } from 'node:test'

const tokens = readFileSync(new URL('../src/tokens.css', import.meta.url), 'utf8')
const websitePath = new URL('../../../styles.css', import.meta.url)
const names = ["container-max","container-gutter","bg","bg-soft","bg-deep","panel","line","line-deep","text","text-soft","text-faint","white","blue","cyan","red","amber","glow","shadow","shadow-strong","radius-sm","radius-md","radius-lg","radius-pill"]
const token = (source, name) => source.match(new RegExp('--' + name + '\\s*:\\s*([^;]+);'))?.[1].trim()

test('public market has all corporate brand tokens', () => {
  for (const name of names) assert.ok(token(tokens, 'site-' + name), name)
})

test('market public brand tokens match the authoritative corporate website', { skip: !existsSync(websitePath) && 'Standalone market build has no corporate website source' }, () => {
  const website = readFileSync(websitePath, 'utf8')
  const root = website.match(/:root\\s*\\{([^}]+)\\}/)?.[1]
  assert.ok(root)
  for (const name of names) assert.equal(token(tokens, 'site-' + name), token(root, name), name)
  const font = website.match(/body\\s*\\{[\\s\\S]*?font-family:\\s*([^;]+);/)?.[1].replace(/\\s+/g, ' ').trim()
  assert.equal(token(tokens, 'site-font'), font)
})
