// The old named market route is kept only as a compatibility handoff.
const supportContextKeys = [
  'scene', 'order_no', 'catalog_id', 'pkg_id', 'item_name',
  'complaint_type', 'artifact', 'account_custom', 'ticket_id', 'ticket_no',
] as const

export type ConsultationRole = 'x' | 'c'

export function initialConsultationRole(search: string): ConsultationRole {
  return new URLSearchParams(search).get('role') === 'c' ? 'c' : 'x'
}

function supportContext(query: Record<string, unknown>): URLSearchParams {
  const params = new URLSearchParams()
  for (const key of supportContextKeys) {
    const raw = query[key]
    const value = Array.isArray(raw) ? raw[0] : raw
    if (typeof value === 'string' && value) params.set(key, value)
  }
  return params
}

export function officialSupportHref(query: Record<string, unknown>): string {
  const params = supportContext(query)
  params.set('role', 'c')
  return '/solutions.html?' + params.toString() + '#online-consultation'
}

export function supportLoginHref(search: string): string {
  const params = supportContext(Object.fromEntries(new URLSearchParams(search)))
  const suffix = params.toString()
  const target = '/customer-service' + (suffix ? '?' + suffix : '')
  return '/market/login?redirect=' + encodeURIComponent(target)
}
