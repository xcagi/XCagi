import { industryHandoverRoute } from '@/router/industryHandoverRoute'
import { modView } from '@/router/modViews'

const mid = 'chain-retail-industry'
const name = mid + '-transfer-review'
const path = '/mod/' + mid + '/transfer-review'
const modRoutes = [{ path, name, component: modView(mid, 'TransferReview.vue'), meta: { mod: mid, title: '门店调拨核对' } }]
const modMenu = [{ id: name, label: '门店调拨核对', icon: 'fa-briefcase', path }]
const handover = industryHandoverRoute(mid, '门店调拨交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
