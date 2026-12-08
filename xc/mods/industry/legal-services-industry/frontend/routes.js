const modId = 'legal-services-industry'
const path = '/mod/legal-services-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '法律服务工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '法律服务工作区', mod: modId },
}]

export { modRoutes, modMenu }
