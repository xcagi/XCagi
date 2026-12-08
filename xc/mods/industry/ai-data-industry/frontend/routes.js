const path = "/mod/ai-data-industry/workspace"
const modRoutes = [{ path, name: 'ai-data-industry-workspace', component: () => import('@/components/industry/TechnologyBusinessWorkspace.vue'), props: { modId: 'ai-data-industry' }, meta: { title: '人工智能与数据服务工作区', mod: 'ai-data-industry' } }]
const modMenu = [{ id: 'ai-data-industry-workspace', label: '人工智能与数据服务工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
