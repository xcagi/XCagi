import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('machinery-equipment-industry', '机加工件交检')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
