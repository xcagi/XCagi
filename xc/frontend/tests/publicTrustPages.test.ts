import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { runInThisContext } from 'node:vm'
import { afterEach, expect, it, vi } from 'vitest'

const site = join(process.cwd(), '../../成都修茈科技有限公司')
const read = (name: string) => readFileSync(join(site, name), 'utf8')
const page = (name: string) => new DOMParser().parseFromString(read(name), 'text/html')
const historyFile = JSON.parse(read('data/release-history.json')) as {
  release_history: { version: string; publication_state: string }[]
}

afterEach(() => { vi.unstubAllGlobals() })

it('serves the public version history before JavaScript runs', () => {
  const history = page('download-releases.html').getElementById('release-history')!
  const versions = Array.from(history.querySelectorAll('.version-number'), row => row.textContent)
  const publishedHistory = historyFile.release_history.filter(row => row.publication_state !== 'withdrawn')
  expect(versions).toEqual(publishedHistory.map(row => 'v' + row.version))
  expect(history.querySelectorAll('article')).toHaveLength(versions.length)
})

it('provides usable download and store destinations before the latest release is checked', () => {
  const home = page('index.html')
  const download = page('download.html')
  expect(home.body.textContent).not.toContain('正在核对官方下载版本')
  expect(download.getElementById('version')?.textContent).not.toContain('正在获取最新版本')
  const main = download.querySelector('main')!
  expect(main.querySelector('a[href="/download-release.json"]')).not.toBeNull()
  expect(main.querySelector('a[href="/market/ai-store"]')).not.toBeNull()
  expect(main.querySelector('#download-archive a')?.getAttribute('href')).toBe('/verify.html#verified-history')
  expect(main.querySelector('a[download]')).toBeNull()
})

it('ships the historical machine records and verifies the snapshot against their original files', () => {
  execFileSync(process.execPath, [join(site, 'scripts/sync-verify-evidence.mjs'), '--check'])
  const history = page('verify.html').getElementById('verified-history')!
  expect(history.textContent).toContain('Windows')
  expect(history.textContent).toContain('1.0.0.5')
  expect(history.querySelectorAll('a[href]').length).toBeGreaterThan(0)
})

it('reads the published download record on demand and retries a failed read', async () => {
  const source = page('verify.html')
  document.body.replaceChildren(...Array.from(source.body.childNodes, node => document.importNode(node, true)))
  const details = document.querySelector<HTMLDetailsElement>('#download-evidence')!
  const stamp = document.querySelector('[data-ssot="updated-stamp"]')!.textContent
  const sourcePath = document.querySelector('#download-evidence-source')!.getAttribute('href')!
  const record = JSON.parse(read(sourcePath.slice(1))) as {
    version: string; artifacts: { filename: string; bytes: number; sha256: string }[]
  }
  let data: unknown = null
  const request = vi.fn(async (_url: string) => ({
    ok: data !== null, status: data === null ? 503 : 200,
    headers: { get: () => 'application/json' }, json: async () => data,
  }))
  vi.stubGlobal('fetch', request)
  runInThisContext(read('release-data.js'))
  const script = Array.from(source.scripts).find(node => !node.src && node.textContent?.includes('function loadRecord()'))!
  runInThisContext(script.textContent!)
  expect(document.body.textContent).toContain('18/18')
  expect(request).not.toHaveBeenCalled()
  details.open = true
  details.dispatchEvent(new Event('toggle'))
  const retry = document.querySelector<HTMLButtonElement>('#retry-evidence')!
  await vi.waitFor(() => expect(retry.hidden).toBe(false))
  expect(document.getElementById('evidence-status')!.textContent).toContain('暂时无法读取')
  data = { ...record, artifacts: [{ filename: 'incomplete' }] }
  retry.click()
  await vi.waitFor(() => expect(retry.disabled).toBe(false))
  expect(document.querySelectorAll('#evidence-files li')).toHaveLength(0)
  data = record
  retry.click()
  await vi.waitFor(() => expect(retry.hidden).toBe(true))
  expect(document.querySelector('[data-ssot="updated-stamp"]')!.textContent).toBe(stamp)
  const rows = Array.from(document.querySelectorAll('#evidence-files li'), row => row.textContent)
  expect(rows).toEqual(record.artifacts.map(file => file.filename + ' · ' + file.bytes + ' 字节' + file.sha256))
  for (const [url] of request.mock.calls) expect(url).toBe(sourcePath)
})

it('uses platform names without obsolete mobile product labels on public pages and AI reference text', () => {
  for (const name of ['index.html', 'download.html', 'services.html', 'solutions.html', 'release-data.js', 'llms.txt']) {
    expect(read(name)).not.toMatch(/实验版|实验骨架|非签约级/)
  }
  expect(read('llms.txt')).toContain('Android、iOS 和 HarmonyOS')
  expect(read('index.html')).toContain('各平台实际可用功能、版本与交付状态')
})

it('reads the live release projection, retries outages and rejects mismatched builds without inventing machine evidence', async () => {
  const source = page('verify.html')
  document.body.replaceChildren(...Array.from(source.body.childNodes, node => document.importNode(node, true)))
  const sha = 'a'.repeat(40)
  const digest = 'b'.repeat(64)
  const version = '1.0.1.1'
  const root = 'https://xiu-ci.com/xcagi-v' + version
  const identity = { git_sha: sha, release_id: 'xcagi-' + version + '-' + sha }
  const pointer = { ...identity, download_version: version, version_lock: version, release_ready: true, manifest_url: root + '/manifest.json' }
  const filename = 'XCAGI-Enterprise-Setup-' + version + '-x64.exe'
  const manifest = { ...identity, schema: 'xcagi.download_manifest/v1', version, release_ready: true,
    channels: { official_download: { enterprise: { win: { filename, url: root + '/enterprise/' + filename, size: 12345, sha256: digest } } } } }
  let online = false
  let actual: unknown = manifest
  const request = vi.fn(async (url: string) => {
    const value = online ? url === '/download-release.json' ? pointer : url === root + '/manifest.json' ? actual : null : null
    return { ok: value !== null, headers: { get: () => 'application/json' }, json: async () => value }
  })
  vi.stubGlobal('fetch', request)
  runInThisContext(read('release-data.js'))
  const script = Array.from(source.scripts).find(node => !node.src && node.textContent?.includes('function refreshCurrentEvidence()'))!
  runInThisContext(script.textContent!)
  const retry = document.querySelector<HTMLButtonElement>('#retry-current-evidence')!
  const status = document.getElementById('current-evidence-status')!
  const list = document.getElementById('current-evidence-files')!
  await vi.waitFor(() => expect(status.textContent).toContain('暂时无法读取'))
  expect(retry.hidden).toBe(false)
  expect(list.children).toHaveLength(0)
  online = true
  retry.click()
  await vi.waitFor(() => expect(list.children).toHaveLength(1))
  expect(list.textContent).toContain(version)
  expect(list.textContent).toContain(digest)
  expect(status.textContent).toContain('实机验收状态仍以对应独立记录为准')
  expect(request.mock.calls.filter(([url]) => url === '/download-release.json')).toHaveLength(2)
  actual = { ...manifest, git_sha: 'c'.repeat(40) }
  retry.click()
  await vi.waitFor(() => expect(status.textContent).toContain('身份不一致'))
  expect(list.children).toHaveLength(0)
  expect(document.getElementById('verified-history')!.textContent).toContain('18/18')
})
