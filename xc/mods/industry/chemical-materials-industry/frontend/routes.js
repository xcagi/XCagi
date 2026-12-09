import { industryHandoverRoute } from '@/router/industryHandoverRoute'
import { modView } from '@/router/modViews'

const modRoutes = [{ path: '/mod/chemical-materials-industry/planning', name: 'chemical-materials-industry-planning', component: modView('chemical-materials-industry', 'IndustryWorkbench.vue'), meta: { title: '化工与新材料工作台', mod: 'chemical-materials-industry' } }]
const modMenu = [{"id":"chemical-materials-industry-planning","label":"化工与新材料工作台","icon":"fa-industry","path":"/mod/chemical-materials-industry/planning"}]
const handover = industryHandoverRoute('chemical-materials-industry', '成品包装批次移交')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
modRoutes.push({ path: '/mod/chemical-materials-industry/packaging-receipt', name: 'chemical-materials-industry-packaging-receipt', component: modView('chemical-materials-industry', 'PackagingReceipt.vue'), meta: { title: '成品包装批次点收', mod: 'chemical-materials-industry' } })
modMenu.push({"id":"chemical-materials-industry-packaging-receipt","label":"成品包装批次点收","icon":"fa-briefcase","path":"/mod/chemical-materials-industry/packaging-receipt"})
export { modRoutes, modMenu }
