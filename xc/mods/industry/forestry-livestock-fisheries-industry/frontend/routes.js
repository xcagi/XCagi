import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('forestry-livestock-fisheries-industry', '产出批次收储核对')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const storagePlan = {"id":"forestry-livestock-fisheries-industry-storage-plan","label":"收储计划结案核对","icon":"fa-clipboard-check","path":"/mod/forestry-livestock-fisheries-industry/storage-plan"}
modRoutes.push({ path: storagePlan.path, name: storagePlan.id, meta: { mod: 'forestry-livestock-fisheries-industry', title: storagePlan.label }, component: () => import('./views/StoragePlan.vue') })
modMenu.push(storagePlan)
export { modRoutes, modMenu }
