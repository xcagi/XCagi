import type { Router } from 'vue-router'
import { accountLicensePlanId, isAuthFormRoute, pickRedirectFromRoute, pickRegistrationNextFromRoute, safeRedirectPath, xcagiRegistrationSource } from '../authPaths'
import { consumeBrowserHandoff, takeBrowserHandoff } from '../infrastructure/storage/fhdMarketHandoff'
import { useAuthStore } from '../stores/auth'
import { officialSupportHref } from '../corp-butler/consultationRole'

export function installAuthGuards(router: Router): void {
  router.beforeEach(async (to) => {
    const matched = Array.isArray(to.matched) ? to.matched : []
    const requiresAuth = matched.some((record) => record.meta.auth) || Boolean(to.meta.auth)
    const requiresAdmin = matched.some((record) => record.meta.admin) || Boolean(to.meta.admin)

    const auth = useAuthStore()
    const handoff = takeBrowserHandoff(to)
    if (handoff) {
      const cleanTarget = safeRedirectPath(handoff.target)
      try {
        await consumeBrowserHandoff(handoff)
        if (!(await auth.refreshSession(true))) throw new Error('登录连接已失效')
        return {
          path: cleanTarget.split('?')[0],
          query: Object.fromEntries(new URLSearchParams(cleanTarget.split('?')[1] || '')),
          hash: '',
          replace: true,
        }
      } catch {
        return { name: 'login', query: { redirect: cleanTarget, handoff: 'expired' }, replace: true }
      }
    }

    if (to.name === 'customer-service') {
      window.location.replace(officialSupportHref(to.query))
      return false
    }

    // Consume the code against its original /plans target before moving a
    // software purchase to the existing account checkout page.
    if (to.name === 'plans' && accountLicensePlanId(to.query.plan)) {
      return { name: 'account-plans', query: to.query, replace: true }
    }

    if (to.name === 'about' && to.hash === '#ai-market') {
      return { name: 'ai-store', replace: true }
    }

    if (isAuthFormRoute(to)) {
      if (to.query.handoff === 'expired') return undefined
      if (auth.hasToken()) {
        const user = await auth.refreshSession()
        if (user) {
          if (to.name === 'register' && xcagiRegistrationSource(to)) {
            return pickRegistrationNextFromRoute(to)
          }
          return pickRedirectFromRoute(to)
        }
      }
    }

    if (requiresAuth && !auth.hasToken()) {
      return { name: 'login', query: { redirect: to.fullPath } }
    }
    if (requiresAdmin) {
      const user = await auth.refreshSession()
      if (!user) return { name: 'login' }
      if (!user?.is_admin) return { name: 'home' }
    }
    return undefined
  })
}
