const path = "/mod/software-information-industry/workspace"
const modRoutes = [{ path, name: 'software-information-industry-workspace', component: () => import('@/components/industry/TechnologyBusinessWorkspace.vue'), props: { modId: 'software-information-industry' }, meta: { title: '软件与信息技术工作区', mod: 'software-information-industry' } }]
const modMenu = [{ id: 'software-information-industry-workspace', label: '软件与信息技术工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
