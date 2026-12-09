import { createApp } from 'vue'
import TmsWorkspace from '../views/TmsWorkspace.vue'
import '../views/tms.css'

export function mount(element, sdk) {
  const style = document.createElement('link')
  style.rel = 'stylesheet'
  style.href = new URL('./index.css', import.meta.url).href
  document.head.append(style)
  const app = createApp(TmsWorkspace, { sdk })
  app.mount(element)
  return () => {
    app.unmount()
    style.remove()
  }
}
