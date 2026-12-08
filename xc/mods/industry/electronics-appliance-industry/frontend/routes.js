import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('electronics-appliance-industry', '装配批次送检')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
