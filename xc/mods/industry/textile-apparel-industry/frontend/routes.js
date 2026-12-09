import { industryHandoverRoute } from '@/router/industryHandoverRoute'
import { modView } from '@/router/modViews'

const modRoutes = [{ path: '/mod/textile-apparel-industry/planning', name: 'textile-apparel-industry-planning', component: modView('textile-apparel-industry', 'IndustryWorkbench.vue'), meta: { title: '纺织服装工作台', mod: 'textile-apparel-industry' } }]
const modMenu = [{"id":"textile-apparel-industry-planning","label":"纺织服装工作台","icon":"fa-industry","path":"/mod/textile-apparel-industry/planning"}]
const handover = industryHandoverRoute('textile-apparel-industry', '裁片外协交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
modRoutes.push({ path: '/mod/textile-apparel-industry/cut-receipt', name: 'textile-apparel-industry-cut-receipt', component: modView('textile-apparel-industry', 'CutReceipt.vue'), meta: { title: '裁片外协分项点收', mod: 'textile-apparel-industry' } })
modMenu.push({"id":"textile-apparel-industry-cut-receipt","label":"裁片外协分项点收","icon":"fa-briefcase","path":"/mod/textile-apparel-industry/cut-receipt"})
export { modRoutes, modMenu }
