import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('environment-water-industry', '巡检样品移交')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
