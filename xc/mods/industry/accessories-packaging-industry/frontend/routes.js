import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []

const handover = industryHandoverRoute('accessories-packaging-industry', '包材批次验收')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
