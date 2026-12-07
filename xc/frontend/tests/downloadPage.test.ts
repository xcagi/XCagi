import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { runInThisContext } from 'node:vm'
import { afterEach, expect, it, vi } from 'vitest'

const html = readFileSync(join(process.cwd(), '../../成都修茈科技有限公司/download.html'), 'utf8')
const shared = readFileSync(join(process.cwd(), '../../成都修茈科技有限公司/release-data.js'), 'utf8')
const script = html.split('<script>')[1].split('</script>')[0]
const sha = 'a'.repeat(40)
const digest = 'b'.repeat(64)
const root = 'https://xiu-ci.com/xcagi-v1.0.0.5'
const identity = { version: '1.0.0.5', git_sha: sha, release_id: `xcagi-1.0.0.5-${sha}` }
const pointer = (ready: boolean, extra = {}) => ({ ...identity, download_version: '1.0.0.5', release_ready: ready, release_root: root, ...extra })
const entry = (filename: string) => ({ filename, url: `${root}/enterprise/${filename}`, sha256: digest, size: 1048576 })
const manifest = (macs: string[]) => ({
  ...identity, schema: 'xcagi.download_manifest/v1', release_ready: true,
  channels: { official_download: { enterprise: {
    win: entry('XCAGI-Enterprise-Setup-1.0.0.5-x64.exe'),
    mac: macs.map((arch) => entry(`XCAGI-Enterprise-1.0.0.5-mac-${arch}.dmg`)),
  } } },
})
const interimName = 'XCAGI-Enterprise-Setup-1.0.0.5-x64-unsigned.exe'
const interim = (url = `${root}/enterprise/${sha}/${digest}/${interimName}`) => ({
  schema: 'xcagi.windows_interim_release/v1', version: '1.0.0.5', git_sha: sha, download_allowed: true,
  signature_status: 'unsigned', stable_auto_update: false, risk_acceptance: { expires_at: '2999-01-01T00:00:00Z' },
  artifact: { platform: 'windows', arch: 'x64', filename: interimName, sha256: digest, size: 1048576, url },
})

function stopReleaseWatch() {
  const releaseWindow = window as unknown as { XCReleaseData?: { stopWatching?: () => void } }
  releaseWindow.XCReleaseData?.stopWatching?.()
}

async function open(files: Record<string, unknown>, search = '') {
  stopReleaseWatch()
  window.history.replaceState(null, '', `/download${search}`)
  const page = new DOMParser().parseFromString(html, 'text/html').body
  document.body.replaceChildren(...Array.from(page.childNodes, (node) => document.importNode(node, true)))
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
    ok: url in files, headers: { get: () => 'application/json' }, json: async () => files[url],
  })))
  runInThisContext(shared)
  runInThisContext(script)
  await new Promise((resolve) => setTimeout(resolve))
  const links = Array.from(document.querySelectorAll('.download-item'))
  return Object.fromEntries(links.map((link) => [link.querySelector('strong')?.textContent, link.getAttribute('href')]))
}

afterEach(() => { stopReleaseWatch(); vi.unstubAllGlobals() })
it('offers stable installers only when the pointer and manifest agree on a ready release', async () => {
  const stable = { [`${root}/manifest.json`]: manifest(['arm64']) }
  expect(await open({ ...stable, '/download-release.json': pointer(true) })).toEqual({
    'Windows 64 位': `${root}/enterprise/XCAGI-Enterprise-Setup-1.0.0.5-x64.exe`,
    'macOS · Apple Silicon': `${root}/enterprise/XCAGI-Enterprise-1.0.0.5-mac-arm64.dmg`, 'macOS · Intel': null,
  })
  expect(document.getElementById('pending')?.hidden).toBe(false)
  for (const release of [pointer(false), pointer(true, { git_sha: 'c'.repeat(40) })]) {
    expect(Object.values(await open({ ...stable, '/download-release.json': release }))).toEqual([null, null, null])
    expect(document.getElementById('pending')?.hidden).toBe(false)
  }
})

it('never hands an Intel Mac the Apple Silicon image', async () => {
  const files = (macs: string[]) => ({ '/download-release.json': pointer(true), [`${root}/manifest.json`]: manifest(macs) })
  const armOnly = await open(files(['arm64']))
  expect([armOnly['macOS · Apple Silicon'], armOnly['macOS · Intel']]).toEqual([`${root}/enterprise/XCAGI-Enterprise-1.0.0.5-mac-arm64.dmg`, null])
  expect((await open(files(['arm64', 'x64']), '?macArch=x64'))['macOS · Intel']).toBe(`${root}/enterprise/XCAGI-Enterprise-1.0.0.5-mac-x64.dmg`)
})

it('accepts immutable Mac URLs only for the current official build and architecture', async () => {
  const current = manifest(['arm64', 'x64'])
  for (const row of current.channels.official_download.enterprise.mac) row.url = `${root}/builds/${sha}/enterprise/${row.filename}`
  const files = { '/download-release.json': pointer(true), [`${root}/manifest.json`]: current }
  const links = await open(files)
  expect(links['macOS · Apple Silicon']).toBe(current.channels.official_download.enterprise.mac[0].url)
  expect(links['macOS · Intel']).toBe(current.channels.official_download.enterprise.mac[1].url)
  const row = current.channels.official_download.enterprise.mac[1]
  for (const url of [row.url.replace(sha, 'c'.repeat(40)), row.url.replace('https://xiu-ci.com', 'https://example.com'), row.url.replace('mac-x64.dmg', 'mac-arm64.dmg')]) {
    row.url = url
    expect((await open(files))['macOS · Intel']).toBeNull()
  }
  current.channels.official_download.enterprise.win.url = `${root}/builds/${sha}/enterprise/${current.channels.official_download.enterprise.win.filename}`
  expect((await open(files))['Windows 64 位']).toBeNull()
})

it('lists the Windows interim installer only at the path the release workflow publishes', async () => {
  const files = { '/download-release.json': pointer(false) }
  const valid = await open({ ...files, '/download-windows-hotfix.json': interim() })
  expect(valid['Windows 64 位 · 临时交付 v1.0.0.5']).toBe(interim().artifact.url)
  expect(valid['macOS · Apple Silicon']).toBeNull()
  expect(document.getElementById('download-note')?.textContent).toContain('不进入稳定自动更新')
  const forged = await open({ ...files, '/download-windows-hotfix.json': interim(`https://example.com/${interimName}`) })
  expect(forged['Windows 64 位']).toBeNull()
})

it('refreshes published downloads on reconnection and fails closed on withdrawal', async () => {
  const files: Record<string, unknown> = {
    '/download-release.json': pointer(false),
    [`${root}/manifest.json`]: manifest(['arm64']),
  }
  expect(Object.values(await open(files))).toEqual([null, null, null])
  files['/download-release.json'] = pointer(true)
  window.dispatchEvent(new Event('online'))
  await new Promise((resolve) => setTimeout(resolve))
  expect(document.querySelector('.download-item')?.getAttribute('href')).toBe(
    `${root}/enterprise/XCAGI-Enterprise-Setup-1.0.0.5-x64.exe`,
  )
  delete files['/download-release.json']
  window.dispatchEvent(new Event('online'))
  await new Promise((resolve) => setTimeout(resolve))
  expect(Array.from(document.querySelectorAll('.download-item')).map((link) => link.getAttribute('href'))).toEqual([null, null, null])
  expect(document.getElementById('version')?.textContent).toContain('暂不可用')
})

it('removes old downloads when refreshed release identities disagree', async () => {
  const files: Record<string, unknown> = {
    '/download-release.json': pointer(true),
    [`${root}/manifest.json`]: manifest(['arm64']),
  }
  await open(files)
  files['/download-release.json'] = pointer(true, { git_sha: 'c'.repeat(40) })
  window.dispatchEvent(new Event('focus'))
  await new Promise((resolve) => setTimeout(resolve))
  expect(Array.from(document.querySelectorAll('.download-item')).map((link) => link.getAttribute('href'))).toEqual([null, null, null])
})

it('keeps build identities out of the customer download page while retaining verification access', async () => {
  await open({ '/download-release.json': pointer(true), [`${root}/manifest.json`]: manifest(['arm64']) })
  const row = document.querySelector('.download-item')
  expect(row?.textContent).toContain('v1.0.0.5 · 1 MB')
  expect(document.querySelector('#artifact-details')).toBeNull()
  expect(document.querySelector('main')?.textContent).not.toContain(sha)
  expect(document.querySelector('main')?.textContent).not.toContain(digest)
  expect(document.querySelector('a[href="/download-release.json"]')).not.toBeNull()
  expect(document.querySelector('a[href="/verify.html"]')).not.toBeNull()
})


it('uses mobile platform names without enabling unverified installers', async () => {
  await open({ '/download-release.json': pointer(false) })
  document.getElementById('android-tab')?.click()
  const rows = Array.from(document.querySelectorAll('.download-item'))
  expect(rows.map(row => row.querySelector('strong')?.textContent)).toEqual(['Android', 'iOS / iPadOS', 'HarmonyOS 鸿蒙'])
  expect(rows.map(row => row.getAttribute('href'))).toEqual([null, null, null])
  expect(document.getElementById('download-note')?.textContent).toContain('实际发布状态')
  expect(document.querySelector('main')?.textContent).not.toContain('实验版')
})
