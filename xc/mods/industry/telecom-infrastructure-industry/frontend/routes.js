const path = "/mod/telecom-infrastructure-industry/workspace"
const modRoutes = [{ path, name: 'telecom-infrastructure-industry-workspace', component: () => import('@/components/industry/TechnologyBusinessWorkspace.vue'), props: { modId: 'telecom-infrastructure-industry' }, meta: { title: '通信与数字基础设施工作区', mod: 'telecom-infrastructure-industry' } }]
const modMenu = [{ id: 'telecom-infrastructure-industry-workspace', label: '通信与数字基础设施工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
