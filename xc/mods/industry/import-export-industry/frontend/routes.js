import { industryHandoverRoute } from '@/router/industryHandoverRoute'
import { modView } from '@/router/modViews'
const mid = 'import-export-industry'
const name = mid + '-packing-review'
const path = '/mod/' + mid + '/packing-review'
const modRoutes = [{ path, name, component: modView(mid, 'PackingReview.vue'), meta: { mod: mid, title: '装箱单核对' } }]
const modMenu = [{ id: name, label: '装箱单核对', icon: 'fa-briefcase', path }]
const handover = industryHandoverRoute('import-export-industry', '货代装箱交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
