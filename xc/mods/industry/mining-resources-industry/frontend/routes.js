import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('mining-resources-industry', '矿料运输磅单核销')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
