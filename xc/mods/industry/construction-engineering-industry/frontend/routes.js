const path = "/mod/construction-engineering-industry/workspace"
const modRoutes = [{ path, name: 'construction-engineering-industry-workspace', component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'), props: { modId: 'construction-engineering-industry' }, meta: { title: '建筑工程工作区', mod: 'construction-engineering-industry' } }]
const modMenu = [{ id: 'construction-engineering-industry-workspace', label: '建筑工程工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
