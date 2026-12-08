const modId = 'human-resources-services-industry'
const path = '/mod/human-resources-services-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '人力资源服务工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '人力资源服务工作区', mod: modId },
}]

export { modRoutes, modMenu }
