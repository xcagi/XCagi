import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('automotive-components-industry', '零部件线边交付')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const lineReceipt = {"id":"automotive-components-industry-line-receipt","label":"线边标签点收","icon":"fa-clipboard-check","path":"/mod/automotive-components-industry/line-receipt"}
modRoutes.push({ path: lineReceipt.path, name: lineReceipt.id, meta: { mod: 'automotive-components-industry', title: lineReceipt.label }, component: () => import('./views/LineReceipt.vue') })
modMenu.push(lineReceipt)
export { modRoutes, modMenu }
