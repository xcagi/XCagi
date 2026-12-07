import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { runInThisContext } from 'node:vm'
import { afterEach, expect, it, vi } from 'vitest'

const site = join(process.cwd(), '../../成都修茈科技有限公司')
const html = readFileSync(join(site, 'download-releases.html'), 'utf8')
const shared = readFileSync(join(site, 'release-data.js'), 'utf8')
const script = html.split('<script>')[1].split('</script>')[0]
const historyPath = '/data/release-history.json'
const sha = 'a'.repeat(40)
const version = '1.0.0.9'
const base = 'https://xiu-ci.com/xcagi-v' + version
const row = { version, kind: 'release', publication_state: 'candidate', title: '每日候选', date: '2026-12-07', notes: ['<img src=x onerror=alert(1)>'] }

function stop() {
  ;(window as unknown as { XCReleaseData?: { stopWatching?: () => void } }).XCReleaseData?.stopWatching?.()
}
const tick = () => new Promise((resolve) => setTimeout(resolve))
async function open(files: Record<string, unknown>) {
  stop()
  const page = new DOMParser().parseFromString(html, 'text/html').body
  document.body.replaceChildren(...Array.from(page.childNodes, (node) => document.importNode(node, true)))
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
    ok: url in files, headers: { get: () => 'application/json' }, json: async () => files[url],
  })))
  runInThisContext(shared)
  runInThisContext(script)
  await tick()
}
afterEach(() => { stop(); vi.unstubAllGlobals() })

it('shows candidates and deduplicates history without inventing a downloadable version', async () => {
  await open({ [historyPath]: { release_history: [row, { ...row }, { ...row, version: '1.0.0.8', publication_state: 'published' }] } })
  expect(document.querySelectorAll('#release-history article')).toHaveLength(2)
  expect(document.getElementById('history-summary')?.textContent).toContain('2 条去重演进记录')
  expect(document.getElementById('release-history')?.textContent).toContain('候选构建（非正式发布）')
  expect(document.getElementById('release-history')?.textContent).toContain('历史已发布（不代表当前可下载）')
  expect(document.getElementById('current-pointer')?.textContent).toContain('暂不可用')
  expect(document.querySelector('#release-history img')).toBeNull()
  expect(document.getElementById('release-history')?.textContent).toContain(row.notes[0])
})

it('updates history on reconnect and keeps current availability independent when history fails', async () => {
  const id = { version, git_sha: sha, release_id: 'xcagi-' + version + '-' + sha }
  const name = 'XCAGI-Enterprise-Setup-' + version + '-x64.exe'
  const files: Record<string, unknown> = {
    [historyPath]: { release_history: [row] },
    '/download-release.json': { ...id, download_version: version, release_root: base, release_ready: true },
    [base + '/manifest.json']: { ...id, schema: 'xcagi.download_manifest/v1', release_ready: true,
      channels: { official_download: { enterprise: { win: { filename: name, url: base + '/enterprise/' + name, sha256: 'b'.repeat(64), size: 1 } } } } },
  }
  await open(files)
  files[historyPath] = { release_history: [{ ...row, version: '1.0.1.0', title: '下一每日候选' }, row] }
  window.dispatchEvent(new Event('online'))
  await tick()
  expect(document.querySelectorAll('#release-history article')).toHaveLength(2)
  expect(document.getElementById('release-history')?.textContent).toContain('下一每日候选')
  expect(document.getElementById('current-platforms')?.textContent).toContain('Windows x64：v' + version)
  delete files[historyPath]
  window.dispatchEvent(new Event('online'))
  await tick()
  expect(document.querySelectorAll('#release-history article')).toHaveLength(0)
  expect(document.getElementById('history-summary')?.textContent).toContain('暂不可用')
  expect(document.getElementById('current-platforms')?.textContent).toContain('Windows x64：v' + version)
})

it('filters historical states and does not link unverified artifacts', async () => {
  await open({ [historyPath]: { release_history: [row, { ...row, version: '1.0.0.8', publication_state: 'published' }] } })
  const filter = document.getElementById('history-filter') as HTMLSelectElement
  filter.value = 'published'
  filter.dispatchEvent(new Event('change'))
  expect(document.querySelectorAll('#release-history article')).toHaveLength(1)
  expect(document.getElementById('release-history')?.textContent).toContain('1.0.0.8')
  expect(document.querySelector('#current-platforms a')).toBeNull()
})
