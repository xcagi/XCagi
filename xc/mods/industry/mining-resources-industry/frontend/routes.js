import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('mining-resources-industry', '矿料运输磅单核销')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const weighReceipt = {"id":"mining-resources-industry-weigh-receipt","label":"运输复磅净重核销","icon":"fa-clipboard-check","path":"/mod/mining-resources-industry/weigh-receipt"}
modRoutes.push({ path: weighReceipt.path, name: weighReceipt.id, meta: { mod: 'mining-resources-industry', title: weighReceipt.label }, component: () => import('./views/WeighReceipt.vue') })
modMenu.push(weighReceipt)
export { modRoutes, modMenu }
