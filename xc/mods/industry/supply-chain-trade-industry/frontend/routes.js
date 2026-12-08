import { industryHandoverRoute } from '@/router/industryHandoverRoute'
const modRoutes = []
const modMenu = []
const handover = industryHandoverRoute('supply-chain-trade-industry', '采购到货核对')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
const review = { id: 'supply-chain-trade-industry-purchase-review', label: '采购订单到货核对', icon: 'fa-clipboard-check', path: '/mod/supply-chain-trade-industry/purchase-review' }
modRoutes.push({ path: review.path, name: review.id, meta: { mod: 'supply-chain-trade-industry', title: review.label }, component: () => import('./views/PurchaseReview.vue') })
modMenu.push(review)
export { modRoutes, modMenu }
