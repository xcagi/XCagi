const modId = 'tourism-sports-venue-industry'
const title = '旅游文体工作区'
const path = `/mod/${modId}/workspace`
const id = `${modId}-workspace`

export const modRoutes = [{
  path,
  name: id,
  component: () => import('@/components/industry/ConstructionBusinessWorkspace.vue'),
  props: { modId },
  meta: { title, mod: modId }
}]

export const modMenu = [{ id, label: title, icon: 'fa-briefcase', path }]
