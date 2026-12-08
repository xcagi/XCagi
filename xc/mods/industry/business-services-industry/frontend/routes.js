const modId = 'business-services-industry'
const path = '/mod/business-services-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '企业服务工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '企业服务工作区', mod: modId },
}]

export { modRoutes, modMenu }
