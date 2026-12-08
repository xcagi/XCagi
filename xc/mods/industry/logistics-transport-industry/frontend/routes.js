import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('logistics-transport-industry', '运单交付签收')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const review = {"id":"logistics-transport-industry-waybill-review","label":"托运单分站签收核对","icon":"fa-clipboard-check","path":"/mod/logistics-transport-industry/waybill-review"}
modRoutes.push({ path: review.path, name: review.id, meta: { mod: 'logistics-transport-industry', title: review.label }, component: () => import('./views/WaybillReview.vue') })
modMenu.push(review)
export { modRoutes, modMenu }
