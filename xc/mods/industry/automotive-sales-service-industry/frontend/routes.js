import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('automotive-sales-service-industry', '车辆交付核对')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
