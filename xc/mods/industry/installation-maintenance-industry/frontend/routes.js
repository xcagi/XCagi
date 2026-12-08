const path = "/mod/installation-maintenance-industry/workspace"
const modRoutes = [{ path, name: 'installation-maintenance-industry-workspace', component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'), props: { modId: 'installation-maintenance-industry' }, meta: { title: '工程安装维保工作区', mod: 'installation-maintenance-industry' } }]
const modMenu = [{ id: 'installation-maintenance-industry-workspace', label: '工程安装维保工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
