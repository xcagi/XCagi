import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('wholesale-distribution-industry', '经销商订单签收')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
