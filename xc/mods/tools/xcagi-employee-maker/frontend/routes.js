import { modView } from '@/router/modViews'

const modRoutes = [{
  path: '/mod/xcagi-employee-maker/workspace',
  name: 'mod-xcagi-employee-maker',
  component: modView('xcagi-employee-maker', 'EmployeeMakerView.vue'),
  meta: { title: 'AI 员工制作', mod: 'xcagi-employee-maker' },
}]
const modMenu = [{ id: 'mod-xcagi-employee-maker', label: 'AI 员工制作', icon: 'fa-user-plus', path: '/mod/xcagi-employee-maker/workspace' }]
export { modRoutes, modMenu }
