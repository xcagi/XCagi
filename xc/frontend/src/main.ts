import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { installStabilityClient } from '@/api/sessionRefresh'
import { bootstrapEditionDefaults, bootstrapEnterpriseShellDefaults } from '@/constants/platformShellMode'
import { installDesktopRendererErrorReporting, reportDesktopRendererFault } from '@/utils/desktopRendererErrors'
import { installDesktopDeviceHeartbeat } from './utils/desktopDeviceHeartbeat'
import { installBackendHealthBridge } from '@/utils/networkStability'
import { initServiceWorker, unregisterStaleServiceWorkers } from './utils/serviceWorker'
import { bindTutorialRouter } from '@/stores/tutorial'
import router from './router'
import { mountApplication } from './mountApplication'

async function bootstrap(): Promise<void> {
  installDesktopRendererErrorReporting()
  bootstrapEditionDefaults()
  bootstrapEnterpriseShellDefaults()
  installStabilityClient()

  if (window.location.pathname === '/desktop-assistant' && window.xcagiDesktopAssistant) {
    bindTutorialRouter(router)
    document.documentElement.classList.add('desktop-assistant-window')
    const { default: DesktopAssistantView } = await import('./views/DesktopAssistantView.vue')
    createApp(DesktopAssistantView).use(createPinia()).mount('#app')
    document.getElementById('app')?.setAttribute('data-startup-mounted', 'true')
    return
  }

  installBackendHealthBridge()
  const host = window.location.hostname
  if (import.meta.env.DEV || host === '127.0.0.1' || host === 'localhost') {
    void unregisterStaleServiceWorkers()
  } else {
    void initServiceWorker().then(status => {
      if (status.registered) console.log(`[Bootstrap] Service Worker ready (offline: ${status.offline})`)
    }).catch(() => {})
  }

  await mountApplication(reportDesktopRendererFault)
  installDesktopDeviceHeartbeat()
}

void bootstrap()
