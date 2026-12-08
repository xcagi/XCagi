const path = "/mod/property-management-industry/workspace"
const modRoutes = [{ path, name: 'property-management-industry-workspace', component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'), props: { modId: 'property-management-industry' }, meta: { title: '物业管理工作区', mod: 'property-management-industry' } }]
const modMenu = [{ id: 'property-management-industry-workspace', label: '物业管理工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
