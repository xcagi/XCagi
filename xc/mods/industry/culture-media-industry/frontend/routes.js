const path = "/mod/culture-media-industry/workspace"
const modRoutes = [{ path, name: 'culture-media-industry-workspace', component: () => import('@/components/industry/TechnologyBusinessWorkspace.vue'), props: { modId: 'culture-media-industry' }, meta: { title: '文化传媒与内容工作区', mod: 'culture-media-industry' } }]
const modMenu = [{ id: 'culture-media-industry-workspace', label: '文化传媒与内容工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
