import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('environment-water-industry', '巡检样品移交')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const sampleReceipt = {"id":"environment-water-industry-sample-receipt","label":"实验室收样分项验收","icon":"fa-clipboard-check","path":"/mod/environment-water-industry/sample-receipt"}
modRoutes.push({ path: sampleReceipt.path, name: sampleReceipt.id, meta: { mod: 'environment-water-industry', title: sampleReceipt.label }, component: () => import('./views/SampleReceipt.vue') })
modMenu.push(sampleReceipt)
export { modRoutes, modMenu }
