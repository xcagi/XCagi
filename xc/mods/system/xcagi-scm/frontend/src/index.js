import { createApp } from 'vue'
import SupplyPlan from '../views/SupplyPlan.vue'
import '../views/supply-plan.css'

export function mount(element, sdk) {
  const style = document.createElement('link')
  style.rel = 'stylesheet'
  style.href = new URL('./index.css', import.meta.url).href
  document.head.append(style)
  const app = createApp(SupplyPlan, { sdk })
  app.mount(element)
  return () => {
    app.unmount()
    style.remove()
  }
}
