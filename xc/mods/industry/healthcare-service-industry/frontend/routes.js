const modId = 'healthcare-service-industry'
const path = '/mod/healthcare-service-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '医疗与健康服务工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '医疗与健康服务工作区', mod: modId },
}]

export { modRoutes, modMenu }
