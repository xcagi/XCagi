const modId = 'education-training-industry'
const path = '/mod/education-training-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '教育与培训工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '教育与培训工作区', mod: modId },
}]

export { modRoutes, modMenu }
