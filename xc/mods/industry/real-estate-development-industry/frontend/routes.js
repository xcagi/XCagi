const path = "/mod/real-estate-development-industry/workspace"
const modRoutes = [{ path, name: 'real-estate-development-industry-workspace', component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'), props: { modId: 'real-estate-development-industry' }, meta: { title: '房地产开发工作区', mod: 'real-estate-development-industry' } }]
const modMenu = [{ id: 'real-estate-development-industry-workspace', label: '房地产开发工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
