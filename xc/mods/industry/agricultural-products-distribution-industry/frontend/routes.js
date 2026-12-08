import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('agricultural-products-distribution-industry', '产地批次到货验收')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const grading = {"id":"agricultural-products-distribution-industry-grading","label":"分级到货验收","icon":"fa-clipboard-check","path":"/mod/agricultural-products-distribution-industry/grading"}
modRoutes.push({ path: grading.path, name: grading.id, meta: { mod: 'agricultural-products-distribution-industry', title: grading.label }, component: () => import('./views/Grading.vue') })
modMenu.push(grading)
export { modRoutes, modMenu }
