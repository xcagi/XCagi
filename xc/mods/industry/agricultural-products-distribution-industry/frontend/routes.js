import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('agricultural-products-distribution-industry', '产地批次到货验收')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
