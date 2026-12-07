import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('automotive-components-industry', '零部件线边交付')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
