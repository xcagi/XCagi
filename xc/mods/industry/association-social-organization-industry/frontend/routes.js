const modId = 'association-social-organization-industry'
const path = '/mod/association-social-organization-industry/workspace'
const modMenu = [{ id: modId + '-workspace', label: '协会与社会组织工作区', icon: 'fa-briefcase', path }]
const modRoutes = [{
  path,
  name: modId + '-workspace',
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title: '协会与社会组织工作区', mod: modId },
}]

export { modRoutes, modMenu }
