const modId = 'financial-insurance-services-industry'
const path = '/mod/financial-insurance-services-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '金融与保险服务工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '金融与保险服务工作区', mod: modId },
}]

export { modRoutes, modMenu }
