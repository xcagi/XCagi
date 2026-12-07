import { modView } from '@/router/modViews'

const modRoutes = [{ path: '/mod/home-furniture-industry/planning', name: 'home-furniture-industry-planning', component: modView('home-furniture-industry', 'IndustryWorkbench.vue'), meta: { title: '家居家具制造工作台', mod: 'home-furniture-industry' } }]
const modMenu = [{"id":"home-furniture-industry-planning","label":"家居家具制造工作台","icon":"fa-industry","path":"/mod/home-furniture-industry/planning"}]
export { modRoutes, modMenu }
