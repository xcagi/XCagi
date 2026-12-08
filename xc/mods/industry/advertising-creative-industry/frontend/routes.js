const path = "/mod/advertising-creative-industry/workspace"
const modRoutes = [{ path, name: 'advertising-creative-industry-workspace', component: () => import('@/components/industry/TechnologyBusinessWorkspace.vue'), props: { modId: 'advertising-creative-industry' }, meta: { title: '广告与创意服务工作区', mod: 'advertising-creative-industry' } }]
const modMenu = [{ id: 'advertising-creative-industry-workspace', label: '广告与创意服务工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
