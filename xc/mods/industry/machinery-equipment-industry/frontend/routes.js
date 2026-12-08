import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('machinery-equipment-industry', '机加工件交检')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const dimensionReceipt = {"id":"machinery-equipment-industry-dimension-receipt","label":"机加工件尺寸公差交检","icon":"fa-clipboard-check","path":"/mod/machinery-equipment-industry/dimension-receipt"}
modRoutes.push({ path: dimensionReceipt.path, name: dimensionReceipt.id, meta: { mod: 'machinery-equipment-industry', title: dimensionReceipt.label }, component: () => import('./views/DimensionReceipt.vue') })
modMenu.push(dimensionReceipt)
export { modRoutes, modMenu }
