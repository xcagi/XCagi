const path = "/mod/internet-platform-industry/workspace"
const modRoutes = [{ path, name: 'internet-platform-industry-workspace', component: () => import('@/components/industry/TechnologyBusinessWorkspace.vue'), props: { modId: 'internet-platform-industry' }, meta: { title: '互联网与平台服务工作区', mod: 'internet-platform-industry' } }]
const modMenu = [{ id: 'internet-platform-industry-workspace', label: '互联网与平台服务工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
