import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('general-manufacturing-industry', '完工工序交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const qualityReceipt = {"id":"general-manufacturing-industry-quality-receipt","label":"完工工序质量点收","icon":"fa-clipboard-check","path":"/mod/general-manufacturing-industry/quality-receipt"}
modRoutes.push({ path: qualityReceipt.path, name: qualityReceipt.id, meta: { mod: 'general-manufacturing-industry', title: qualityReceipt.label }, component: () => import('./views/QualityReceipt.vue') })
modMenu.push(qualityReceipt)
export { modRoutes, modMenu }
