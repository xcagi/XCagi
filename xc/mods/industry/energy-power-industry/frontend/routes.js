import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('energy-power-industry', '设备到场交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
