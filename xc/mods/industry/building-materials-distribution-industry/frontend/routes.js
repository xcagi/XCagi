const path = "/mod/building-materials-distribution-industry/workspace"
const modRoutes = [{ path, name: 'building-materials-distribution-industry-workspace', component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'), props: { modId: 'building-materials-distribution-industry' }, meta: { title: '建材家居流通工作区', mod: 'building-materials-distribution-industry' } }]
const modMenu = [{ id: 'building-materials-distribution-industry-workspace', label: '建材家居流通工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
