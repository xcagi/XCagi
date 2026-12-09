/**
 * Recover stale admin SPA routes only when the server advertises a different
 * hashed Vite entry. Generic network failures must retain the existing fallback.
 */
const ADMIN_ROOT = '/admin/'
const ENTRY_PATTERN = /^\/admin\/assets\/js\/[^/]+-[\w-]+\.js$/
const RECOVERY_PREFIX = 'xcagi:admin-chunk-recovery:'
const PROBE_TIMEOUT_MS = 1500

type RecoveryEnvironment = {
  origin: string
  loadedEntry: string | null
  readLatestEntry: () => Promise<string | null>
  storage: Pick<Storage, 'getItem' | 'setItem'>
  navigate: (href: string) => void
}

export function readAdminEntry(doc: Document, origin: string): string | null {
  const entries = new Set<string>()
  for (const script of doc.querySelectorAll('script[type="module"][src]')) {
    try {
      const url = new URL(script.getAttribute('src') || '', origin + ADMIN_ROOT)
      if (url.origin === origin && ENTRY_PATTERN.test(url.pathname)) entries.add(url.pathname)
    } catch {
      // Invalid or unrelated script URLs are not release evidence.
    }
  }
  return entries.size === 1 ? [...entries][0] : null
}

async function fetchLatestEntry(origin: string): Promise<string | null> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS)
  try {
    const response = await fetch(origin + ADMIN_ROOT, {
      cache: 'no-store',
      credentials: 'same-origin',
      redirect: 'error',
      signal: controller.signal,
      headers: { Accept: 'text/html' },
    })
    if (!response.ok || !response.headers.get('content-type')?.toLowerCase().includes('text/html')) return null
    const doc = new DOMParser().parseFromString(await response.text(), 'text/html')
    return readAdminEntry(doc, origin)
  } finally {
    clearTimeout(timer)
  }
}

function browserEnvironment(): RecoveryEnvironment {
  const origin = window.location.origin
  return {
    origin,
    loadedEntry: readAdminEntry(document, origin),
    readLatestEntry: () => fetchLatestEntry(origin),
    storage: window.sessionStorage,
    navigate: href => window.location.assign(href),
  }
}

/** Called only for recognised route chunk failures in the production admin SPA. */
export async function tryRecoverAdminRouteChunk(
  targetHref: string,
  stillCurrent: () => boolean,
  environment?: RecoveryEnvironment,
): Promise<boolean> {
  try {
    if (!stillCurrent()) return false
    const env = environment ?? browserEnvironment()
    const target = new URL(targetHref, env.origin)
    if (target.origin !== env.origin || !target.pathname.startsWith(ADMIN_ROOT)) return false
    if (!env.loadedEntry || !ENTRY_PATTERN.test(env.loadedEntry)) return false
    const latest = await env.readLatestEntry()
    if (!latest || !ENTRY_PATTERN.test(latest) || latest === env.loadedEntry || !stillCurrent()) return false

    // Persist BEFORE navigation. An old cached HTML response after the reload
    // must not trigger a second reload for the same target build, even on a
    // different failed route. A later distinct release gets its own budget.
    const key = RECOVERY_PREFIX + latest
    if (env.storage.getItem(key) !== null) return false
    env.storage.setItem(key, '1')
    if (env.storage.getItem(key) !== '1') return false
    env.navigate(target.href)
    return true
  } catch {
    // Network, storage/privacy restrictions or navigation errors: fail closed.
    return false
  }
}
