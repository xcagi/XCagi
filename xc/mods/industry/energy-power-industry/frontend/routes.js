import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('energy-power-industry', '设备到场交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const arrival = {"id":"energy-power-industry-arrival-acceptance","label":"设备到场分项验收","icon":"fa-clipboard-check","path":"/mod/energy-power-industry/arrival-acceptance"}
modRoutes.push({ path: arrival.path, name: arrival.id, meta: { mod: 'energy-power-industry', title: arrival.label }, component: () => import('./views/ArrivalAcceptance.vue') })
modMenu.push(arrival)
export { modRoutes, modMenu }
