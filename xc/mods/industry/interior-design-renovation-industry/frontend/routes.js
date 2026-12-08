const path = "/mod/interior-design-renovation-industry/workspace"
const modRoutes = [{ path, name: 'interior-design-renovation-industry-workspace', component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'), props: { modId: 'interior-design-renovation-industry' }, meta: { title: '装修设计工作区', mod: 'interior-design-renovation-industry' } }]
const modMenu = [{ id: 'interior-design-renovation-industry-workspace', label: '装修设计工作区', icon: 'fa-briefcase', path }]
export { modRoutes, modMenu }
