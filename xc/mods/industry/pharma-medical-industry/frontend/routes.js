import { modView } from '@/router/modViews'

const modRoutes = [{ path: '/mod/pharma-medical-industry/planning', name: 'pharma-medical-industry-planning', component: modView('pharma-medical-industry', 'IndustryWorkbench.vue'), meta: { title: '医药与医疗器械工作台', mod: 'pharma-medical-industry' } }]
const modMenu = [{"id":"pharma-medical-industry-planning","label":"医药与医疗器械工作台","icon":"fa-industry","path":"/mod/pharma-medical-industry/planning"}]
export { modRoutes, modMenu }
