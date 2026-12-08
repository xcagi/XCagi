import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('ecommerce-retail-industry', '包裹履约核销')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
