const modId = 'social-work-service-industry'
const path = '/mod/social-work-service-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '社会工作与服务工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '社会工作与服务工作区', mod: modId },
}]

export { modRoutes, modMenu }
