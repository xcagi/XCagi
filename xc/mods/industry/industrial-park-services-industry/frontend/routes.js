const modId = 'industrial-park-services-industry'
const path = '/mod/industrial-park-services-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '园区与产业服务工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '园区与产业服务工作区', mod: modId },
}]

export { modRoutes, modMenu }
