import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = [];
const modMenu = [];

const handover = industryHandoverRoute('coating-industry', '成品批次经销交付')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu };
