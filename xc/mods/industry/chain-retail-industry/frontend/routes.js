import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('chain-retail-industry', '门店调拨交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
