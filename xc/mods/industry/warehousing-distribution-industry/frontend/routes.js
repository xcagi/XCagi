import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('warehousing-distribution-industry', '波次出库交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const review = {"id":"warehousing-distribution-industry-wave-review","label":"波次待交接复核","icon":"fa-clipboard-check","path":"/mod/warehousing-distribution-industry/wave-review"}
modRoutes.push({ path: review.path, name: review.id, meta: { mod: 'warehousing-distribution-industry', title: review.label }, component: () => import('./views/WaveReview.vue') })
modMenu.push(review)
export { modRoutes, modMenu }
