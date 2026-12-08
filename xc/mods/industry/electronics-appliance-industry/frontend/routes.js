import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('electronics-appliance-industry', '装配批次送检')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const serialReceipt = {"id":"electronics-appliance-industry-serial-receipt","label":"装配送检序列号点收","icon":"fa-clipboard-check","path":"/mod/electronics-appliance-industry/serial-receipt"}
modRoutes.push({ path: serialReceipt.path, name: serialReceipt.id, meta: { mod: 'electronics-appliance-industry', title: serialReceipt.label }, component: () => import('./views/SerialReceipt.vue') })
modMenu.push(serialReceipt)
export { modRoutes, modMenu }
