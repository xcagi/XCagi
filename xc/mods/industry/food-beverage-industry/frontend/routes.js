import { industryHandoverRoute } from '@/router/industryHandoverRoute'
import { modView } from '@/router/modViews'

const modRoutes = [{ path: '/mod/food-beverage-industry/planning', name: 'food-beverage-industry-planning', component: modView('food-beverage-industry', 'IndustryWorkbench.vue'), meta: { title: '食品饮料制造工作台', mod: 'food-beverage-industry' } }]
const modMenu = [{"id":"food-beverage-industry-planning","label":"食品饮料制造工作台","icon":"fa-industry","path":"/mod/food-beverage-industry/planning"}]
const handover = industryHandoverRoute('food-beverage-industry', '成品批次冷链交接')
modRoutes.push(handover.route)
modMenu.push(handover.menu)
modRoutes.push({ path: '/mod/food-beverage-industry/cold-chain-receipt', name: 'food-beverage-industry-cold-chain-receipt', component: modView('food-beverage-industry', 'ColdChainReceipt.vue'), meta: { title: '冷链批次到仓点收', mod: 'food-beverage-industry' } })
modMenu.push({"id":"food-beverage-industry-cold-chain-receipt","label":"冷链批次到仓点收","icon":"fa-briefcase","path":"/mod/food-beverage-industry/cold-chain-receipt"})
export { modRoutes, modMenu }
