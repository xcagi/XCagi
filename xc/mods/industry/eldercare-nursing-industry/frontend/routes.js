const modId = 'eldercare-nursing-industry'
const path = '/mod/eldercare-nursing-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '养老与护理工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '养老与护理工作区', mod: modId },
}]

export { modRoutes, modMenu }
