// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest'
import { readAdminEntry, tryRecoverAdminRouteChunk } from './adminRouteChunkRecovery'

const origin = 'https://example.test'
const oldEntry = '/admin/assets/js/index-old123.js'
const newEntry = '/admin/assets/js/index-new456.js'
const target = '/admin/employee-autonomy?tab=health#proof'

function environment() {
  const entries = new Map<string, string>()
  return {
    origin,
    loadedEntry: oldEntry,
    readLatestEntry: vi.fn<() => Promise<string | null>>().mockResolvedValue(newEntry),
    storage: {
      getItem: (key: string) => entries.get(key) ?? null,
      setItem: (key: string, value: string) => { entries.set(key, value) },
    },
    navigate: vi.fn<(href: string) => void>(),
  }
}

describe('admin route chunk release recovery', () => {
  it('reads only the unique hashed, same-origin admin entry from HTML', () => {
    const doc = new DOMParser().parseFromString(
      '<script type="module" src="/admin/assets/js/index-new456.js"></script>' +
      '<script type="module" src="https://elsewhere.test/admin/assets/js/index-other.js"></script>' +
      '<script type="module" src="/src/main.ts"></script>', 'text/html',
    )
    expect(readAdminEntry(doc, origin)).toBe(newEntry)
    const another = doc.createElement('script')
    another.type = 'module'
    another.src = oldEntry
    doc.head.append(another)
    expect(readAdminEntry(doc, origin)).toBeNull()
  })

  it('reloads the failed destination including search and hash exactly once for a release', async () => {
    const env = environment()
    expect(await tryRecoverAdminRouteChunk(target, () => true, env)).toBe(true)
    expect(env.navigate).toHaveBeenCalledExactlyOnceWith(origin + target)
    // Simulate stale HTML surviving a reload, with the same session storage.
    const reloaded = { ...env, navigate: vi.fn() }
    expect(await tryRecoverAdminRouteChunk('/admin/xcmax-admin', () => true, reloaded)).toBe(false)
    expect(reloaded.navigate).not.toHaveBeenCalled()
    env.readLatestEntry.mockResolvedValue('/admin/assets/js/index-next789.js')
    expect(await tryRecoverAdminRouteChunk('/admin/xcmax-admin', () => true, env)).toBe(true)
    expect(env.navigate).toHaveBeenCalledTimes(2)
  })

  it('keeps the fallback for identical, missing, or unreachable release evidence', async () => {
    const env = environment()
    env.readLatestEntry.mockResolvedValueOnce(oldEntry).mockResolvedValueOnce(null).mockRejectedValueOnce(new TypeError('offline'))
    for (let i = 0; i < 3; i++) expect(await tryRecoverAdminRouteChunk(target, () => true, env)).toBe(false)
    expect(env.navigate).not.toHaveBeenCalled()
  })

  it('does not reload after another navigation supersedes the failed route', async () => {
    const env = environment()
    let current = true
    env.readLatestEntry.mockImplementationOnce(async () => { current = false; return newEntry })
    expect(await tryRecoverAdminRouteChunk(target, () => current, env)).toBe(false)
    expect(env.navigate).not.toHaveBeenCalled()
    expect(await tryRecoverAdminRouteChunk(target, () => true, env)).toBe(true)
  })

  it('rejects external and non-admin destinations and unverified storage', async () => {
    const env = environment()
    expect(await tryRecoverAdminRouteChunk('https://elsewhere.test/admin/employee-autonomy', () => true, env)).toBe(false)
    expect(await tryRecoverAdminRouteChunk('/login', () => true, env)).toBe(false)
    expect(env.readLatestEntry).not.toHaveBeenCalled()
    env.storage.setItem = () => { throw new Error('storage unavailable') }
    expect(await tryRecoverAdminRouteChunk(target, () => true, env)).toBe(false)
    expect(env.navigate).not.toHaveBeenCalled()
  })
})
