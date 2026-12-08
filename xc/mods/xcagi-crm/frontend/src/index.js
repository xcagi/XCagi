import { createApp } from 'vue'
import CrmWorkspace from '../views/CrmWorkspace.vue'
import { crmSdkKey } from '../workspace'
import '../views/crm.css'

export function mount(element, sdk) {
  const style = document.createElement('link')
  style.rel = 'stylesheet'
  style.href = new URL('./index.css', import.meta.url).href
  document.head.append(style)
  const app = createApp(CrmWorkspace)
  app.provide(crmSdkKey, sdk)
  app.mount(element)
  return () => {
    app.unmount()
    style.remove()
  }
}
