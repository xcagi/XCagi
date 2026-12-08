const modId = 'event-convention-services-industry'
const path = '/mod/event-convention-services-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '会展与商务活动工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '会展与商务活动工作区', mod: modId },
}]

export { modRoutes, modMenu }
