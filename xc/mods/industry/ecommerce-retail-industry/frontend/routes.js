import { industryHandoverRoute } from '@/router/industryHandoverRoute'
import { modView } from '@/router/modViews'

const mid = 'ecommerce-retail-industry'
const name = mid + '-fulfillment-review'
const path = '/mod/' + mid + '/fulfillment-review'
const modRoutes = [{ path, name, component: modView(mid, 'FulfillmentReview.vue'), meta: { mod: mid, title: '履约差异核对' } }]
const modMenu = [{ id: name, label: '履约差异核对', icon: 'fa-briefcase', path }]
const handover = industryHandoverRoute(mid, '包裹履约核销')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
