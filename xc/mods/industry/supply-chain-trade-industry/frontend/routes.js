import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('supply-chain-trade-industry', '采购到货核对')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
