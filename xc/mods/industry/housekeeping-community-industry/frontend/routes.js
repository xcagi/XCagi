const modId = 'housekeeping-community-industry'
const title = '家政工作区'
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
