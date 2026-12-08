const modId = 'public-facility-operations-industry'
const path = '/mod/public-facility-operations-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '公共设施运营工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '公共设施运营工作区', mod: modId },
}]

export { modRoutes, modMenu }
