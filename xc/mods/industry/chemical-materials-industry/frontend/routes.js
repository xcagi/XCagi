import { modView } from '@/router/modViews'

const modRoutes = [{ path: '/mod/chemical-materials-industry/planning', name: 'chemical-materials-industry-planning', component: modView('chemical-materials-industry', 'IndustryWorkbench.vue'), meta: { title: '化工与新材料工作台', mod: 'chemical-materials-industry' } }]
const modMenu = [{"id":"chemical-materials-industry-planning","label":"化工与新材料工作台","icon":"fa-industry","path":"/mod/chemical-materials-industry/planning"}]
export { modRoutes, modMenu }
