import { modView } from '@/router/modViews'

const modRoutes = [{ path: '/mod/food-beverage-industry/planning', name: 'food-beverage-industry-planning', component: modView('food-beverage-industry', 'IndustryWorkbench.vue'), meta: { title: '食品饮料制造工作台', mod: 'food-beverage-industry' } }]
const modMenu = [{"id":"food-beverage-industry-planning","label":"食品饮料制造工作台","icon":"fa-industry","path":"/mod/food-beverage-industry/planning"}]
export { modRoutes, modMenu }
