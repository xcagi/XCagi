const path = "/mod/research-technology-industry/workspace"
const modRoutes = [{ path, name: 'research-technology-industry-workspace', component: () => import('@/components/industry/TechnologyBusinessWorkspace.vue'), props: { modId: 'research-technology-industry' }, meta: { title: '科研与技术服务工作区', mod: 'research-technology-industry' } }]
const modMenu = [{ id: 'research-technology-industry-workspace', label: '科研与技术服务工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
