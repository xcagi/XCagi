import { modView } from '@/router/modViews'

const modRoutes = [{
  path: '/mod/xcagi-module-maker/workspace',
  name: 'mod-xcagi-module-maker',
  component: modView('xcagi-module-maker', 'ModuleMakerView.vue'),
  meta: { title: '模块制作', mod: 'xcagi-module-maker' },
}]
const modMenu = [{ id: 'mod-xcagi-module-maker', label: '模块制作', icon: 'fa-cubes', path: '/mod/xcagi-module-maker/workspace' }]
export { modRoutes, modMenu }
