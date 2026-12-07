import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('logistics-transport-industry', '运单交付签收')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
