import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { runInThisContext } from 'node:vm'
import { afterEach, expect, it, vi } from 'vitest'

const site = join(process.cwd(), '../../成都修茈科技有限公司')
const html = readFileSync(join(site, 'download-releases.html'), 'utf8')
const shared = readFileSync(join(site, 'release-data.js'), 'utf8')
const script = html.split('<script>')[1].split('</script>')[0]
const historyPath = '/data/release-history.json'
const row = { version: '1.0.0.9', kind: 'release', publication_state: 'candidate',
  title: '每日候选构建', date: '2026-12-07', notes: [
    '新增：小C身份与成长记录。',
    '优化：长任务断线恢复。',
    '架构：统一执行与记忆入口。',
    '交付：桌面与移动端共享任务状态；统一候选构建入口。',
    '待全端候选构建、签名回执和渠道读回。',
    '修复：<img src=x onerror=alert(1)>',
    '修复：内部记录 https://private.example/path',
    '优化：SHA-256 与 CI 门禁。',
  ] }
const history = () => document.getElementById('release-history')!
function stop() {
  ;(window as unknown as { XCReleaseData?: { stopWatching?: () => void } }).XCReleaseData?.stopWatching?.()
}
const tick = () => new Promise((resolve) => setTimeout(resolve))
async function open(files: Record<string, unknown>) {
  stop()
  const page = new DOMParser().parseFromString(html, 'text/html').body
  document.body.replaceChildren(...Array.from(page.childNodes, (node) => document.importNode(node, true)))
  const fetchMock = vi.fn(async (url: string) => ({
    ok: url in files, headers: { get: () => 'application/json' }, json: async () => files[url],
  }))
  vi.stubGlobal('fetch', fetchMock)
  runInThisContext(shared)
  runInThisContext(script)
  await tick()
  return fetchMock
}
afterEach(() => { stop(); vi.unstubAllGlobals() })

it('highlights product changes and architecture, keeps build-only version nodes without exposing internal notes or claiming release', async () => {
  const fetchMock = await open({ [historyPath]: { release_history: [
    row, { ...row },
    { ...row, version: '1.0.0.8', notes: ['原包哈希、签名、安装及真机验收待核对。'] },
    { ...row, version: '1.0.0.7', publication_state: 'withdrawn' },
    { ...row, version: '1.0.0.6', publication_state: 'published', title: '统一桌面发布', notes: ['新增：桌面工作台。'] },
  ] } })
  expect(history().querySelectorAll('article')).toHaveLength(3)
  expect(history().textContent).toContain('1.0.0.8')
  expect(history().textContent).toContain('暂无已整理的产品功能说明')
  expect(history().querySelectorAll('.featured')).toHaveLength(1)
  expect(history().textContent).toContain('新增能力')
  expect(history().textContent).toContain('核心架构')
  expect(history().textContent).toContain('统一执行与记忆入口')
  expect(history().textContent).toContain('桌面与移动端共享任务状态')
  expect(history().textContent).not.toContain('研发进展 · 尚未正式发布')
  expect(history().querySelector('.featured .history-meta .version-state')).toBeNull()
  expect(Array.from(history().querySelectorAll('.history-meta .version-state'), el => el.textContent)).toEqual(['正式发布'])
  expect(history().textContent).toContain('正式发布')
  for (const hidden of ['1.0.0.7', 'SHA-256', 'CI 门禁', '签名回执', '候选构建入口', 'private.example', 'onerror']) {
    expect(history().textContent).not.toContain(hidden)
  }
  expect(history().querySelector('img')).toBeNull()
  expect(history().querySelector('a')).toBeNull()
  expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([historyPath])
  expect(document.querySelector('main a[href="/download"]')).not.toBeNull()
})

it('retains intermediate HarmonyOS versions from curated history without promoting candidates', async () => {
  const projection = JSON.parse(readFileSync(join(site, 'data/release-history.json'), 'utf8'))
  await open({ [historyPath]: projection })
  const versions = Array.from(history().querySelectorAll('.version-number'), el => el.textContent)
  const first = versions.indexOf('v1.0.0.9')
  expect(first).toBeGreaterThanOrEqual(0)
  expect(versions.slice(first, first + 4)).toEqual(['v1.0.0.9', 'v1.0.0.8', 'v1.0.0.7', 'v1.0.0.6'])
  expect(history().textContent).toContain('鸿蒙端架构统一')
  expect(history().textContent).toContain('鸿蒙端适配进展')
  expect(history().textContent).toContain('鸿蒙客户端接入统一产品版本管理')
  expect(history().textContent).toContain('推进鸿蒙 ARM64 客户端构建')
  expect(history().textContent).not.toContain('未签名构建候选')
  expect(history().textContent).not.toContain('AppScope')
})

it('keeps historical milestones without inventing formal publication', async () => {
  await open({ [historyPath]: { release_history: [
    { version: '10.0.0', kind: 'milestone', publication_state: 'unknown', title: '单轨架构', date: '2026-06-03',
      notes: ['移除双事件入口，统一为单轨事件总线。', 'CI 覆盖率门禁提升。'] },
    { version: '1.0.0.5', kind: 'release', publication_state: 'unknown', title: 'Mac 更新优化',
      notes: ['修复应用内更新退出与重启；构建 SHA 与回执待核对。'] },
  ] } })
  expect(history().querySelectorAll('article')).toHaveLength(2)
  expect(history().textContent).toContain('单轨事件总线')
  expect(history().textContent).toContain('修复应用内更新退出与重启')
  expect(history().textContent).toContain('历史里程碑')
  expect(history().textContent).toContain('历史演进')
  expect(history().textContent).not.toContain('正式发布')
  expect(history().textContent).not.toContain('回执')
})

it('refreshes the one product history source and keeps the visible history on transport failure', async () => {
  const files: Record<string, unknown> = { [historyPath]: { release_history: [row] } }
  const fetchMock = await open(files)
  const first = history().firstChild
  window.dispatchEvent(new Event('online'))
  await tick()
  expect(history().firstChild).toBe(first)
  files[historyPath] = { release_history: [{ ...row, version: '1.0.1.0', notes: ['新增：新的任务能力。'] }, row] }
  window.dispatchEvent(new Event('online'))
  await tick()
  expect(history().querySelectorAll('article')).toHaveLength(2)
  expect(history().textContent).toContain('新的任务能力')
  delete files[historyPath]
  window.dispatchEvent(new Event('online'))
  await tick()
  expect(history().querySelectorAll('article')).toHaveLength(2)
  expect(document.getElementById('history-summary')?.textContent).toContain('暂时无法刷新')
  files[historyPath] = { release_history: [] }
  window.dispatchEvent(new Event('online'))
  await tick()
  expect(history().querySelectorAll('article')).toHaveLength(0)
  expect(document.getElementById('history-summary')?.textContent).toContain('暂无产品更新')
  expect(fetchMock.mock.calls.every(([url]) => url === historyPath)).toBe(true)
})
