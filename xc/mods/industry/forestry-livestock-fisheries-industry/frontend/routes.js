import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('forestry-livestock-fisheries-industry', '产出批次收储核对')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
