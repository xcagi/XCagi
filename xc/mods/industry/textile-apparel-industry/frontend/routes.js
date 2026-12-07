import { modView } from '@/router/modViews'

const modRoutes = [{ path: '/mod/textile-apparel-industry/planning', name: 'textile-apparel-industry-planning', component: modView('textile-apparel-industry', 'IndustryWorkbench.vue'), meta: { title: '纺织服装工作台', mod: 'textile-apparel-industry' } }]
const modMenu = [{"id":"textile-apparel-industry-planning","label":"纺织服装工作台","icon":"fa-industry","path":"/mod/textile-apparel-industry/planning"}]
export { modRoutes, modMenu }
