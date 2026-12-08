import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('agriculture-planting-industry', '采收批次交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const weighing = {"id":"agriculture-planting-industry-weighing","label":"采收过磅验收","icon":"fa-clipboard-check","path":"/mod/agriculture-planting-industry/weighing"}
modRoutes.push({ path: weighing.path, name: weighing.id, meta: { mod: 'agriculture-planting-industry', title: weighing.label }, component: () => import('./views/Weighing.vue') })
modMenu.push(weighing)
export { modRoutes, modMenu }
