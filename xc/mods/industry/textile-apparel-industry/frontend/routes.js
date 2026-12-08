import { industryHandoverRoute } from '@/router/industryHandoverRoute'
import { modView } from '@/router/modViews'

const modRoutes = [{ path: '/mod/textile-apparel-industry/planning', name: 'textile-apparel-industry-planning', component: modView('textile-apparel-industry', 'IndustryWorkbench.vue'), meta: { title: '纺织服装工作台', mod: 'textile-apparel-industry' } }]
const modMenu = [{"id":"textile-apparel-industry-planning","label":"纺织服装工作台","icon":"fa-industry","path":"/mod/textile-apparel-industry/planning"}]
const handover = industryHandoverRoute('textile-apparel-industry', '裁片外协交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
export { modRoutes, modMenu }
