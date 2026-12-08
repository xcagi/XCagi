import { industryHandoverRoute } from '@/router/industryHandoverRoute'
import { modView } from '@/router/modViews'

const modRoutes = [{ path: '/mod/packaging-printing-industry/planning', name: 'packaging-printing-industry-planning', component: modView('packaging-printing-industry', 'IndustryWorkbench.vue'), meta: { title: '包装印刷工作台', mod: 'packaging-printing-industry' } }]
const modMenu = [{"id":"packaging-printing-industry-planning","label":"包装印刷工作台","icon":"fa-industry","path":"/mod/packaging-printing-industry/planning"}]
const handover = industryHandoverRoute('packaging-printing-industry', '印件成品交付')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
