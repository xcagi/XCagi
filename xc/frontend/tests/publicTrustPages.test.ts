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

it('keeps machine evidence readable when the live verification request fails', async () => {
  const source = page('verify.html')
  const historyText = source.getElementById('verified-history')!.textContent
  document.body.replaceChildren(...Array.from(source.body.childNodes, node => document.importNode(node, true)))
  const request = vi.fn(async () => ({
    ok: false, status: 503, headers: { get: () => 'application/json' },
  }))
  vi.stubGlobal('fetch', request)
  runInThisContext(read('release-data.js'))
  const verify = Array.from(source.scripts).find(script =>
    !script.src && script.textContent?.includes('/site/data/public-site.json'),
  )
  expect(verify).toBeDefined()
  runInThisContext(verify!.textContent!)
  await vi.waitFor(() => {
    expect(document.querySelector('[data-ssot="updated-stamp"]')?.textContent).toContain('暂时无法读取')
  })
  expect(request.mock.calls.length).toBeGreaterThan(0)
  expect(document.getElementById('verified-history')?.textContent).toBe(historyText)
  expect(document.getElementById('retry-evidence')?.hidden).toBe(false)
})


it('uses platform names without obsolete mobile product labels on public pages and AI reference text', () => {
  for (const name of ['index.html', 'download.html', 'services.html', 'solutions.html', 'release-data.js', 'llms.txt']) {
    expect(read(name)).not.toMatch(/实验版|实验骨架|非签约级/)
  }
  expect(read('llms.txt')).toContain('Android、iOS 和 HarmonyOS')
  expect(read('index.html')).toContain('各平台实际可用功能、版本与交付状态')
})
