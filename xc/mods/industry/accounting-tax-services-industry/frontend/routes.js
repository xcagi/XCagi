const modId = 'accounting-tax-services-industry'
const path = '/mod/accounting-tax-services-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '财税与会计服务工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '财税与会计服务工作区', mod: modId },
}]

export { modRoutes, modMenu }
