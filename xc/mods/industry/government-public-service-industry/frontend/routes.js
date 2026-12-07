const modId = 'government-public-service-industry'
const path = '/mod/government-public-service-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '政府与公共事业工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '政府与公共事业工作区', mod: modId },
}]

export { modRoutes, modMenu }
