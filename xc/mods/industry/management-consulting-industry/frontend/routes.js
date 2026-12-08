const modId = 'management-consulting-industry'
const path = '/mod/management-consulting-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '咨询与管理服务工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '咨询与管理服务工作区', mod: modId },
}]

export { modRoutes, modMenu }
