import assert from 'node:assert/strict'
import { test } from 'node:test'
import { bindMarkdownCopyButtons } from '../src/utils/markdownCopy.ts'

function codeButton(code) {
  const clicks = []
  return {
    dataset: {},
    textContent: '复制',
    parentElement: { parentElement: { querySelector: (selector) => {
      assert.equal(selector, '.md-code__body')
      return { textContent: code }
    } } },
    addEventListener(type, handler) {
      assert.equal(type, 'click')
      clicks.push(handler)
    },
    async click() {
      assert.equal(clicks.length, 1)
      await clicks[0]()
    },
  }
}

test('code copy binds once per rendered button, copies literal text, and binds new nodes', async (t) => {
  const writes = []
  const timers = []
  const originalClipboard = Object.getOwnPropertyDescriptor(globalThis.navigator, 'clipboard')
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  Object.defineProperty(globalThis.navigator, 'clipboard', { configurable: true, value: {
    async writeText(text) { writes.push(text) },
  } })
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    setTimeout(callback, ms) { assert.equal(ms, 1400); timers.push(callback) },
  } })
  t.after(() => {
    if (originalClipboard) Object.defineProperty(globalThis.navigator, 'clipboard', originalClipboard)
    else delete globalThis.navigator.clipboard
    if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow)
    else delete globalThis.window
  })
  let button = codeButton('A < B & C')
  const host = { querySelectorAll(selector) {
    assert.equal(selector, '.md-code__copy')
    return [button]
  } }
  bindMarkdownCopyButtons(host)
  bindMarkdownCopyButtons(host)
  await button.click()
  assert.deepEqual(writes, ['A < B & C'])
  assert.equal(button.textContent, '已复制')
  timers.shift()()
  assert.equal(button.textContent, '复制')
  button = codeButton('next')
  bindMarkdownCopyButtons(host)
  await button.click()
  assert.deepEqual(writes, ['A < B & C', 'next'])
  globalThis.navigator.clipboard.writeText = async () => { throw new Error('denied') }
  await button.click()
  assert.equal(button.textContent, '复制失败')
  timers.shift()()
  assert.equal(button.textContent, '复制失败')

  globalThis.navigator.clipboard.writeText = async () => {}
  await button.click()
  await button.click()
  assert.equal(button.textContent, '已复制')
  timers.shift()()
  assert.equal(button.textContent, '已复制')
  timers.shift()()
  assert.equal(button.textContent, '复制')

  let resolveFirst
  globalThis.navigator.clipboard.writeText = () => new Promise((resolve) => { resolveFirst = resolve })
  const first = button.click()
  globalThis.navigator.clipboard.writeText = async () => { throw new Error('denied') }
  await button.click()
  resolveFirst()
  await first
  assert.equal(button.textContent, '复制失败')
  assert.equal(timers.length, 0)
})
