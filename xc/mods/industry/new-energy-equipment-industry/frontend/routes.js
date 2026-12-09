import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('new-energy-equipment-industry', '项目设备出厂交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const equipmentDispatch = {"id":"new-energy-equipment-industry-equipment-dispatch","label":"逐台设备出厂交接核对","icon":"fa-clipboard-check","path":"/mod/new-energy-equipment-industry/equipment-dispatch"}
modRoutes.push({ path: equipmentDispatch.path, name: equipmentDispatch.id, meta: { mod: 'new-energy-equipment-industry', title: equipmentDispatch.label }, component: () => import('./views/EquipmentDispatch.vue') })
modMenu.push(equipmentDispatch)
export { modRoutes, modMenu }
