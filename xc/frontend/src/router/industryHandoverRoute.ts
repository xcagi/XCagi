export function industryHandoverRoute(modId: string, title: string) {
  const path = '/mod/' + modId + '/handover'
  const name = modId + '-handover'
  return {
    route: { path, name, props: { modId }, meta: { mod: modId, title },
      component: () => import('@/components/industry/IndustryHandover.vue') },
    menu: { id: name, label: title, icon: 'fa-briefcase', path },
  }
}
