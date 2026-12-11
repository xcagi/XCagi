import { defineComponent, h, onBeforeUnmount, shallowRef, ref, type Component } from 'vue'
import { useRouter, type RouteRecordRaw } from 'vue-router'
import RouteLoadingFeedback from '@/components/shell/RouteLoadingFeedback.vue'
import RouteFallbackPanel from '@/components/shell/RouteFallbackPanel.vue'
import { tryRecoverAdminRouteChunk } from '@/utils/adminRouteChunkRecovery'
import { isChunkLoadError } from '@/utils/routeLoadState'

type PageImport = () => Promise<{ default: Component }>

// Keep the router's permission guards and redirects. Only after the route
// commits does the outlet start its import. A slow page cannot own navigation.
export function withAdminPage(route: RouteRecordRaw): RouteRecordRaw {
  if (route.redirect || route.meta?.publicAccess || route.meta?.hideChrome ||
      typeof route.component !== 'function' || route.component.length !== 0) return route

  const load = route.component as PageImport
  const component = defineComponent({
    name: 'AdminRoutePage',
    inheritAttrs: false,
    setup(_, { attrs, slots }) {
      const router = useRouter()
      const page = shallowRef<Component>()
      const failed = ref(false)
      let active = true
      let attempt = 0
      let timer: ReturnType<typeof setTimeout> | undefined
      onBeforeUnmount(() => {
        active = false
        clearTimeout(timer)
      })
      // Retry only this page. A late import or release probe must not replace a
      // newer attempt or force the administrator back through startup.
      function openPage() {
        if (!active) return
        const request = ++attempt
        const path = router.currentRoute.value.fullPath
        const current = () => active && request === attempt
        failed.value = false
        clearTimeout(timer)
        timer = setTimeout(() => { if (current()) failed.value = true }, 12_000)
        void Promise.resolve().then(load).then(module => {
          if (current()) page.value = module.default
        }).catch(error => {
          if (!current()) return
          failed.value = true
          const sameTarget = () => current() && router.currentRoute.value.fullPath === path
          if (import.meta.env.PROD && isChunkLoadError(error) && sameTarget()) {
            void tryRecoverAdminRouteChunk(router.resolve(path).href, sameTarget)
          }
        }).finally(() => { if (current()) clearTimeout(timer) })
      }
      openPage()

      return () => {
        if (page.value) return h(page.value, attrs, slots)
        if (failed.value) return h(RouteFallbackPanel, {
          mode: 'chunk-error', path: router.currentRoute.value.fullPath, retryPage: openPage, class: 'route-view-shell',
        })
        return h(RouteLoadingFeedback, { active: true, immediate: true, stage: '正在打开' + String(route.meta?.title || '页面') })
      }
    },
  })
  return { ...route, component } as RouteRecordRaw
}
