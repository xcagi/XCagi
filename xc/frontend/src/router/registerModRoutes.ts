import { getAppBase } from '@/utils/apiBase'
import type { Router, RouteRecordRaw } from 'vue-router'
import type { RuntimeModMetadata } from '@/utils/runtimeModSdk'
import { captureAuthSession } from '@/utils/authSessionCache'

export type ModRouteApiEntry = { mod_id: string; routes_path: string; runtime?: RuntimeModMetadata }

type RuntimeRegistration = {
  revision: string
  names: Set<string>
  remove: (() => void)[]
  routes: RouteRecordRaw[]
  current: () => boolean
}
const runtimeRegistrationsByRouter = new WeakMap<Router, Map<string, RuntimeRegistration>>()

function retireRuntimeRoutes(router: Router, modId: string): void {
  const registrations = runtimeRegistrationsByRouter.get(router)
  const previous = registrations?.get(modId)
  registrations?.delete(modId)
  previous?.remove.forEach(remove => remove())
}

/** Retire obsolete account/session routes before matching a new navigation. */
export function retireStaleRuntimeRoutes(router: Router): void {
  for (const [modId, registration] of runtimeRegistrationsByRouter.get(router) ?? []) {
    if (!registration.current()) retireRuntimeRoutes(router, modId)
  }
}

export async function resolveInstalledEntry(router: Router, modId: string) {
  const current = captureAuthSession()
  const { fetchModRoutesPayloadShared } = await import('@/utils/modRoutesSharedFetch')
  const entries = await fetchModRoutesPayloadShared()
  const entry = entries?.find(row => row.mod_id === modId && row.runtime)
  if (entry && current() && registerRuntimeRoutes(router, entry, current) === 'ok') return entry.runtime?.routes[0]?.path
}

function registerRuntimeRoutes(
  router: Router, entry: ModRouteApiEntry, current: () => boolean,
): 'ok' | 'invalid' | 'failed' {
  if (!current()) return 'failed'
  const metadata = entry.runtime
  if (!metadata || metadata.mod_id !== entry.mod_id || metadata.sdk_version !== 1 ||
    !/^[a-z0-9][a-z0-9_-]{0,95}$/.test(entry.mod_id) ||
    !/^[a-f0-9]{64}$/.test(metadata.package_sha256) ||
    typeof metadata.owner_scope !== 'string' || !metadata.owner_scope.trim() ||
    typeof metadata.package_version !== 'string' || !metadata.package_version.trim()) return 'invalid'
  const registrations = runtimeRegistrationsByRouter.get(router) ?? new Map<string, RuntimeRegistration>()
  runtimeRegistrationsByRouter.set(router, registrations)
  const previous = registrations.get(entry.mod_id)
  const prefix = `/mod/${entry.mod_id}`
  const names = new Set<string>(), paths = new Set<string>()
  if (!Array.isArray(metadata.routes) || !metadata.routes.length || !metadata.routes.every(route => {
    if (!route || typeof route.path !== 'string' || typeof route.name !== 'string' || typeof route.title !== 'string' ||
      !/^\/[A-Za-z0-9/_-]+$/.test(route.path) || !route.name.startsWith(`runtime-${entry.mod_id}-`) ||
      !(route.path === prefix || route.path.startsWith(prefix + '/')) ||
      names.has(route.name) || paths.has(route.path)) return false
    if (router.getRoutes().some(existing => (existing.name === route.name || existing.path === route.path) &&
      !(typeof existing.name === 'string' && previous?.names.has(existing.name) && existing.meta.mod === entry.mod_id))) return false
    // A host parameterized Mod path is also a collision, even if its text differs.
    if (router.resolve(route.path).matched.some(existing =>
      existing.path.startsWith('/mod/') && existing.path.includes(':') && existing.meta.mod !== entry.mod_id
    )) return false
    names.add(route.name); paths.add(route.path)
    return true
  })) return 'invalid'
  const revision = JSON.stringify([metadata.owner_scope, metadata.package_sha256, metadata.package_version, metadata.routes])
  if (previous?.revision === revision) return 'ok'
  const routes = metadata.routes.map(route => ({
    path: route.path,
    name: route.name,
    component: () => import('@/views/RuntimeModView.vue'),
    props: { modId: entry.mod_id },
    meta: { title: route.title, mod: entry.mod_id },
  }) as RouteRecordRaw)
  retireRuntimeRoutes(router, entry.mod_id)
  const remove: (() => void)[] = []
  try {
    for (const route of routes) {
      if (!current()) throw new Error('auth session changed during route registration')
      remove.push(router.addRoute(route))
    }
    // A session can change synchronously inside a router hook or registration.
    if (!current()) throw new Error('auth session changed during route registration')
    registrations.set(entry.mod_id, { revision, names, routes, current, remove })
    return 'ok'
  } catch {
    remove.reverse().forEach(undo => undo())
    // A transient addRoute failure must not erase the previous valid revision.
    // Never restore a revision whose account or authentication session expired.
    if (previous?.current() && current()) {
      const restored: (() => void)[] = []
      try {
        for (const route of previous.routes) restored.push(router.addRoute(route))
        registrations.set(entry.mod_id, { ...previous, remove: restored })
      } catch {
        restored.reverse().forEach(undo => undo())
        registrations.delete(entry.mod_id)
      }
    }
    return 'failed'
  }
}

/** 避免 main.ts 首屏失败、initialize 稍后成功时重复 addRoute */
const registeredModIds = new Set<string>()
/** 缺失 bundle 的 mod 仅提示一次，避免 prefetch + initialize 双路径刷屏 */
const missingBundleNotifiedModIds = new Set<string>()

/** 工作流单员工 Mod 等仅占位 routes.js（export default []），无独立页面 */
function isIntentionallyEmptyRoutesModule(m: Record<string, unknown>): boolean {
  const def = m.default
  if (Array.isArray(def) && def.length === 0) return true
  const named = m.modRoutes
  if (Array.isArray(named) && named.length === 0) return true
  return false
}

function extractRoutesFromModule(m: Record<string, unknown>): RouteRecordRaw[] {
  const candidates: RouteRecordRaw[][] = []
  for (const v of Object.values(m)) {
    if (!Array.isArray(v) || v.length === 0) continue
    const first = v[0] as Record<string, unknown>
    if (first && typeof first.path === 'string' && (
      'component' in first ||
      'components' in first ||
      'redirect' in first
    )) {
      candidates.push(v as RouteRecordRaw[])
    }
  }
  if (!candidates.length) return []
  // 优先含 children 的父路由（如 approval-hub），避免误选 modMenu 等无 component 的数组
  candidates.sort((a, b) => {
    const aChild = a.some((r) => Array.isArray((r as RouteRecordRaw).children) && (r as RouteRecordRaw).children!.length > 0)
    const bChild = b.some((r) => Array.isArray((r as RouteRecordRaw).children) && (r as RouteRecordRaw).children!.length > 0)
    if (aChild === bChild) return b.length - a.length
    return aChild ? -1 : 1
  })
  return candidates[0]!
}

import { modRouteGlob } from '@/constants/modRouteGlob'
import { isChunkLoadError, markRouteChunkError } from '@/utils/routeLoadState'

const modRouteLoaders = modRouteGlob

function browserFullPath(): string | null {
  if (typeof window === 'undefined' || !window.location) return null
  const base = getAppBase().replace(/\/$/, '')
  let path = window.location.pathname || '/'
  if (base && base !== '/' && path.startsWith(`${base}/`)) {
    path = path.slice(base.length) || '/'
  } else if (base && base !== '/' && path === base) {
    path = '/'
  }
  return `${path}${window.location.search || ''}${window.location.hash || ''}`
}

function isRouterStartLocation(route: Router['currentRoute']['value']): boolean {
  return route.fullPath === '/' && route.matched.length === 0 && !route.name
}

function currentRefreshFullPath(router: Router): string {
  const current = router.currentRoute.value
  const browserPath = browserFullPath()
  if (browserPath && browserPath !== current.fullPath) {
    const resolvedBrowserPath = router.resolve(browserPath)
    if (resolvedBrowserPath.matched.length > 0) {
      return browserPath
    }
  }
  if (isRouterStartLocation(current) && browserPath && browserPath !== current.fullPath) {
    return browserPath
  }
  return current.fullPath || browserPath || '/'
}

function shouldReplaceWithRefreshTarget(router: Router, targetFullPath: string): boolean {
  const resolved = router.resolve(targetFullPath)
  if (resolved.matched.length === 0) return false
  const current = router.currentRoute.value
  if (current.fullPath !== targetFullPath) return true
  if (current.matched.length === 0) return true
  return String(resolved.name || '') !== String(current.name || '')
}

async function waitForRouterReadyOrTimeout(router: Router): Promise<void> {
  await Promise.race([router.isReady().catch(() => undefined), new Promise<void>((resolve) => window.setTimeout(resolve, 500))])
}

async function replaceWithRefreshTarget(router: Router): Promise<void> {
  await waitForRouterReadyOrTimeout(router)
  const targetFullPath = currentRefreshFullPath(router)
  if (shouldReplaceWithRefreshTarget(router, targetFullPath)) {
    await router.replace(targetFullPath)
  }

  window.setTimeout(() => {
    const delayedTargetFullPath = currentRefreshFullPath(router)
    if (!shouldReplaceWithRefreshTarget(router, delayedTargetFullPath)) return
    router.replace(delayedTargetFullPath).catch((e) => {
      if (import.meta.env.DEV) {
        console.warn('[mods] delayed route refresh failed:', e)
      }
    })
  }, 500)
}

function findGlobKeyForMod(modId: string): string | undefined {
  // 兼容平铺 `mods/<id>/` 与分层 `mods/<layer>/<id>/`：按从 key 解析出的 id 比对
  const want = String(modId || '').trim()
  if (!want) return undefined
  return Object.keys(modRouteLoaders).find((k) => modIdFromGlobKey(k) === want)
}

function modIdFromGlobKey(key: string): string | null {
  const norm = key.replace(/\\/g, '/')
  const m = norm.match(/\/(?:mods)\/(?:[^/]+\/)?([^/]+)\/frontend\/routes\.js$/)
  return m?.[1] ? m[1] : null
}

/** 从 Vite glob 预注册全部 Mod 路由（不依赖 /api/mods/routes 返回时机）。 */
export async function registerAllModRoutesFromGlob(router: Router): Promise<void> {
  const entries: ModRouteApiEntry[] = []
  const seen = new Set<string>()
  for (const key of Object.keys(modRouteLoaders)) {
    const mod_id = modIdFromGlobKey(key)
    if (!mod_id || seen.has(mod_id)) continue
    seen.add(mod_id)
    entries.push({ mod_id, routes_path: key })
  }
  if (entries.length) {
    await registerModRoutes(router, entries)
  }
}

const globRegistrations = new WeakMap<Router, Promise<void>>()

/** 首屏与守卫共用路由注册，避免业务页在 addRoute 前落到设置页。 */
export function ensureGlobModRoutes(router: Router): Promise<void> {
  let registration = globRegistrations.get(router)
  if (!registration) {
    registration = registerAllModRoutesFromGlob(router).catch((error) => {
      globRegistrations.delete(router)
      throw error
    })
    globRegistrations.set(router, registration)
  }
  return registration
}

/**
 * Registers mod Vue routes (from mods/<id>/frontend/routes.js) on the app router.
 * Must run after router is created and before navigating to mod paths.
 */
export async function registerModRoutes(
  router: Router,
  entries: ModRouteApiEntry[] | undefined | null,
  options: { reconcileRuntime?: boolean; sessionCurrent?: () => boolean } = {},
): Promise<void> {
  retireStaleRuntimeRoutes(router)
  if (!entries) return
  const session = captureAuthSession()
  // Also fence the session that actually fetched the list. Capturing only at
  // registration time would let an old account's late GET revoke a new account.
  const current = () => session() && (options.sessionCurrent?.() ?? true)
  if (!current()) return
  if (options.reconcileRuntime) {
    const allowed = new Set(entries.filter(entry => entry.runtime !== undefined).map(entry => entry.mod_id))
    for (const modId of runtimeRegistrationsByRouter.get(router)?.keys() ?? []) {
      if (!allowed.has(modId)) retireRuntimeRoutes(router, modId)
    }
  }
  if (!entries.length) return

  let shouldRefreshCurrentRoute = false

  for (const entry of entries) {
    if (!current()) return
    const { mod_id } = entry
    if (entry.runtime !== undefined) {
      const outcome = registerRuntimeRoutes(router, entry, current)
      if (outcome === 'ok') shouldRefreshCurrentRoute = true
      else if (outcome === 'invalid') retireRuntimeRoutes(router, mod_id)
      // A transient failure preserves the last valid revision; invalid contracts revoke it.
      continue
    }
    if (!mod_id || registeredModIds.has(mod_id)) continue
    const key = findGlobKeyForMod(mod_id)
    if (!key || !modRouteLoaders[key]) {
      if (import.meta.env.DEV && !missingBundleNotifiedModIds.has(mod_id)) {
        missingBundleNotifiedModIds.add(mod_id)
        console.info(`[mods] Skip mod "${mod_id}": no frontend routes bundle (expected mods/${mod_id}/frontend/routes.js)`)
      }
      continue
    }
    try {
      const mod = await modRouteLoaders[key]()
      if (!current()) return
      const routes = extractRoutesFromModule(mod)
      for (const r of routes) {
        const currentBefore = router.currentRoute.value
        const beforeNames = new Set(currentBefore.matched.map((m) => String(m.name || '')).filter(Boolean))
        router.addRoute({ ...r, meta: { ...r.meta, mod: mod_id } } as RouteRecordRaw)
        const currentAfter = router.currentRoute.value
        const resolvedAfter = router.resolve(currentRefreshFullPath(router))
        const resolvedNames = resolvedAfter.matched.map((m) => String(m.name || '')).filter(Boolean)
        if (
          resolvedAfter.matched.length > 0 &&
          (currentAfter.matched.length === 0 ||
            String(resolvedAfter.name || '') !== String(currentAfter.name || '') ||
            resolvedNames.some((name) => !beforeNames.has(name)))
        ) {
          shouldRefreshCurrentRoute = true
        }
      }
      if (routes.length) {
        registeredModIds.add(mod_id)
        console.info(`[mods] Registered ${routes.length} route(s) for "${mod_id}"`)
      } else if (isIntentionallyEmptyRoutesModule(mod)) {
        registeredModIds.add(mod_id)
        if (import.meta.env.DEV && !missingBundleNotifiedModIds.has(mod_id)) {
          missingBundleNotifiedModIds.add(mod_id)
          console.info(`[mods] "${mod_id}" has no frontend routes (placeholder bundle)`)
        }
      } else if (import.meta.env.DEV) {
        console.warn(`[mods] No routes extracted from "${mod_id}" bundle — check routes.js exports (named route array).`)
      }
    } catch (e) {
      console.error(`[mods] Failed to load routes for "${mod_id}":`, e)
      if (isChunkLoadError(e)) {
        // 构建哈希变化后旧 Mod chunk 已删除；由 RouteFallbackPanel 提供刷新入口。
        markRouteChunkError(currentRefreshFullPath(router))
        continue
      }
      if (import.meta.env.DEV) {
        console.info('[mods] Hint: after adding mods/*/frontend/routes.js, run `npm run build` (or dev restart) so Vite includes the glob.')
      }
    }
    // 多个 Mod 连续 dynamic import + addRoute 易形成长任务；让出主线程减轻「点不动」感
    await new Promise<void>((r) => window.setTimeout(r, 0))
  }

  if (!current()) return
  const finalTargetFullPath = currentRefreshFullPath(router)
  if (shouldRefreshCurrentRoute || shouldReplaceWithRefreshTarget(router, finalTargetFullPath)) {
    await replaceWithRefreshTarget(router)
  }
}
