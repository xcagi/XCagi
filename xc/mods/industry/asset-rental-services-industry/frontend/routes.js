const modId = 'asset-rental-services-industry'
const path = '/mod/asset-rental-services-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '租赁与资产服务工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '租赁与资产服务工作区', mod: modId },
}]

export { modRoutes, modMenu }
